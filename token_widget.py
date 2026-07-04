#!/usr/bin/env python3
"""
Claude Code Token Budget Widget
================================
A floating desktop widget for Windows (works on macOS/Linux too) that shows
your Claude Code spend against a monthly budget (default $500/month).

How it works
------------
Claude Code writes a JSONL log entry for every assistant message, including
exact token usage, under:

    %USERPROFILE%\\.claude\\projects\\<project>\\*.jsonl   (Windows)
    ~/.claude/projects/<project>/*.jsonl                   (macOS/Linux)

This widget parses those files locally, dedupes entries, prices the tokens
using Anthropic API rates, and renders a small always-on-top card.

No API keys. No network access. No admin rights. No pip installs.
Python standard library only (tkinter ships with the python.org installer).

Usage
-----
    pythonw token_widget.py            # floating widget (no console window)
    python  token_widget.py --report   # plain-text summary in the terminal
    python  token_widget.py --json     # machine-readable summary

Configuration lives in config.json next to this script (created on first
run). Edit it to change the budget, reset day, refresh rate, pricing, etc.
"""

import argparse
import calendar
import glob
import json
import os
import sys
import threading
from datetime import datetime, timedelta, timezone

APP_NAME = "Claude Code Budget"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "monthly_budget_usd": 500.0,
    # Day of month the budget resets (1 = first of the month).
    "reset_day": 1,
    "refresh_seconds": 60,
    # Extra spend (USD) to add for usage on other machines this period.
    "manual_offset_usd": 0.0,
    "window_opacity": 0.96,
    "always_on_top": True,
    "compact_mode": False,
    # Fractions of budget at which to alert (beep + banner) once per period.
    "alert_thresholds": [0.5, 0.8, 0.95],
    # Extra directories to scan for Claude Code project logs, e.g.
    # ["D:\\claude-data\\projects"]. Auto-detected locations are always used.
    "extra_claude_dirs": [],
    # Per-model pricing in USD per million tokens. Matched by substring
    # against the model id, first match wins (order matters). Edit or add
    # entries here if Anthropic pricing changes.
    "pricing": [
        {"match": "fable",       "input": 10.0, "output": 50.0},
        {"match": "mythos",      "input": 10.0, "output": 50.0},
        {"match": "opus-4-1",    "input": 15.0, "output": 75.0},
        {"match": "opus-4-0",    "input": 15.0, "output": 75.0},
        {"match": "opus-4-2025", "input": 15.0, "output": 75.0},
        {"match": "opus",        "input": 5.0,  "output": 25.0},
        {"match": "sonnet-3",    "input": 3.0,  "output": 15.0},
        {"match": "sonnet",      "input": 3.0,  "output": 15.0},
        {"match": "haiku-3-5",   "input": 0.8,  "output": 4.0},
        {"match": "haiku-3",     "input": 0.25, "output": 1.25},
        {"match": "haiku",       "input": 1.0,  "output": 5.0},
    ],
    # Cache multipliers relative to the model's input price.
    "cache_write_5m_multiplier": 1.25,
    "cache_write_1h_multiplier": 2.0,
    "cache_read_multiplier": 0.1,
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            user_cfg = json.load(f)
        cfg.update(user_cfg)
    except FileNotFoundError:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(DEFAULT_CONFIG, f, indent=2)
        except OSError:
            pass  # read-only location; run with defaults
    except (json.JSONDecodeError, OSError):
        pass  # malformed config; run with defaults
    return cfg


# ---------------------------------------------------------------------------
# Locating Claude Code usage logs
# ---------------------------------------------------------------------------

def claude_project_dirs(cfg):
    """All directories that may contain Claude Code project JSONL logs."""
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".claude", "projects"),
        os.path.join(home, ".config", "claude", "projects"),
    ]
    env_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if env_dir:
        candidates.append(os.path.join(env_dir, "projects"))
    candidates.extend(cfg.get("extra_claude_dirs", []))
    return [d for d in dict.fromkeys(candidates) if os.path.isdir(d)]


# ---------------------------------------------------------------------------
# Parsing and pricing
# ---------------------------------------------------------------------------

class UsageEntry:
    __slots__ = ("ts", "model", "input", "output", "cache_write_5m",
                 "cache_write_1h", "cache_read", "cost_usd", "project")

    def __init__(self, ts, model, inp, out, cw5, cw1, cr, cost, project):
        self.ts = ts
        self.model = model
        self.input = inp
        self.output = out
        self.cache_write_5m = cw5
        self.cache_write_1h = cw1
        self.cache_read = cr
        self.cost_usd = cost
        self.project = project


def price_for_model(model, cfg):
    if not model or model == "<synthetic>":
        return None
    m = model.lower()
    for rule in cfg["pricing"]:
        if rule["match"] in m:
            return rule
    return None


def compute_cost(usage, model, cfg):
    """Price one usage record. Returns USD (0.0 for unknown/synthetic models)."""
    rule = price_for_model(model, cfg)
    if rule is None:
        return 0.0
    inp = usage.get("input_tokens", 0) or 0
    out = usage.get("output_tokens", 0) or 0
    cr = usage.get("cache_read_input_tokens", 0) or 0
    # Newer logs break cache writes down by TTL; older ones give one number.
    cc = usage.get("cache_creation") or {}
    cw5 = cc.get("ephemeral_5m_input_tokens")
    cw1 = cc.get("ephemeral_1h_input_tokens", 0) or 0
    if cw5 is None:
        cw5 = usage.get("cache_creation_input_tokens", 0) or 0
        cw1 = 0
    per_tok_in = rule["input"] / 1e6
    per_tok_out = rule["output"] / 1e6
    return (
        inp * per_tok_in
        + out * per_tok_out
        + cw5 * per_tok_in * cfg["cache_write_5m_multiplier"]
        + cw1 * per_tok_in * cfg["cache_write_1h_multiplier"]
        + cr * per_tok_in * cfg["cache_read_multiplier"]
    )


def parse_timestamp(ts_str):
    """ISO-8601 (usually ...Z) -> aware local datetime, or None."""
    if not ts_str:
        return None
    try:
        if ts_str.endswith("Z"):
            ts_str = ts_str[:-1] + "+00:00"
        dt = datetime.fromisoformat(ts_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone()
    except ValueError:
        return None


def parse_jsonl_file(path, cfg, since, seen_ids):
    """Yield UsageEntry objects for assistant messages in one session file."""
    project = os.path.basename(os.path.dirname(path))
    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if '"usage"' not in line:
                    continue  # fast path: skip lines with no token data
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = rec.get("message") or {}
                usage = msg.get("usage")
                if not isinstance(usage, dict):
                    continue
                ts = parse_timestamp(rec.get("timestamp"))
                if ts is None or ts < since:
                    continue
                # Dedupe: the same API response can be logged more than once
                # (e.g. on resume/branch). ccusage uses messageId+requestId.
                msg_id = msg.get("id")
                req_id = rec.get("requestId")
                if msg_id and req_id:
                    key = (msg_id, req_id)
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                model = msg.get("model") or ""
                # Prefer the log's own costUSD if present (older versions),
                # else compute from tokens.
                cost = rec.get("costUSD")
                if not isinstance(cost, (int, float)):
                    cost = compute_cost(usage, model, cfg)
                cc = usage.get("cache_creation") or {}
                cw5 = cc.get("ephemeral_5m_input_tokens")
                cw1 = cc.get("ephemeral_1h_input_tokens", 0) or 0
                if cw5 is None:
                    cw5 = usage.get("cache_creation_input_tokens", 0) or 0
                    cw1 = 0
                entries.append(UsageEntry(
                    ts, model,
                    usage.get("input_tokens", 0) or 0,
                    usage.get("output_tokens", 0) or 0,
                    cw5, cw1,
                    usage.get("cache_read_input_tokens", 0) or 0,
                    cost, project,
                ))
    except OSError:
        pass
    return entries


def period_start(cfg, now=None):
    """Start of the current budget period based on reset_day."""
    now = now or datetime.now().astimezone()
    reset_day = max(1, min(31, int(cfg.get("reset_day", 1))))
    day = min(reset_day, calendar.monthrange(now.year, now.month)[1])
    start = now.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
    if start > now:
        prev_month = (start.replace(day=1) - timedelta(days=1))
        day = min(reset_day, calendar.monthrange(prev_month.year, prev_month.month)[1])
        start = prev_month.replace(day=day, hour=0, minute=0, second=0,
                                   microsecond=0)
    return start


def period_end(cfg, start):
    """Exclusive end of the current budget period (next reset)."""
    reset_day = max(1, min(31, int(cfg.get("reset_day", 1))))
    nxt = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
    day = min(reset_day, calendar.monthrange(nxt.year, nxt.month)[1])
    return nxt.replace(day=day, hour=0, minute=0, second=0, microsecond=0)


class UsageScanner:
    """Scans Claude Code logs, caching per-file results between refreshes."""

    def __init__(self, cfg):
        self.cfg = cfg
        # path -> (mtime, size, [UsageEntry, ...])
        self._file_cache = {}

    def scan(self):
        cfg = self.cfg
        now = datetime.now().astimezone()
        start = period_start(cfg, now)
        end = period_end(cfg, start)
        all_entries = []
        found_any_dir = False
        for base in claude_project_dirs(cfg):
            found_any_dir = True
            for path in glob.iglob(os.path.join(base, "*", "*.jsonl")):
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                # Skip files last touched before this budget period began.
                if st.st_mtime < start.timestamp():
                    continue
                cached = self._file_cache.get(path)
                if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                    entries = cached[2]
                else:
                    entries = parse_jsonl_file(path, cfg, start, set())
                    self._file_cache[path] = (st.st_mtime, st.st_size, entries)
                all_entries.extend(entries)

        # Global dedupe across files: the same API response can be logged in
        # more than one session file (resume / branch), so key on the full
        # identity of the record.
        unique = {}
        for e in all_entries:
            if not (start <= e.ts < end):
                continue  # cached entries can outlive a period rollover
            key = (e.ts.isoformat(), e.model, e.input, e.output,
                   e.cache_read, e.cache_write_5m, e.cache_write_1h)
            if key not in unique:
                unique[key] = e
        entries = list(unique.values())

        return self._summarize(entries, cfg, now, start, end, found_any_dir)

    @staticmethod
    def _summarize(entries, cfg, now, start, end, found_any_dir):
        budget = float(cfg["monthly_budget_usd"])
        offset = float(cfg.get("manual_offset_usd", 0.0))
        total = sum(e.cost_usd for e in entries) + offset

        today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today_cost = sum(e.cost_usd for e in entries if e.ts >= today0)

        # Daily series (last 7 days)
        daily = {}
        for e in entries:
            d = e.ts.date().isoformat()
            daily[d] = daily.get(d, 0.0) + e.cost_usd

        by_model = {}
        for e in entries:
            by_model[e.model or "unknown"] = \
                by_model.get(e.model or "unknown", 0.0) + e.cost_usd

        by_project = {}
        for e in entries:
            by_project[e.project] = by_project.get(e.project, 0.0) + e.cost_usd

        tok = {
            "input": sum(e.input for e in entries),
            "output": sum(e.output for e in entries),
            "cache_write": sum(e.cache_write_5m + e.cache_write_1h
                               for e in entries),
            "cache_read": sum(e.cache_read for e in entries),
        }
        # What the cache-read tokens would have cost at full input price.
        cache_savings = 0.0
        for e in entries:
            rule = price_for_model(e.model, cfg)
            if rule:
                cache_savings += e.cache_read * (rule["input"] / 1e6) \
                    * (1 - cfg["cache_read_multiplier"])

        days_elapsed = max((now - start).total_seconds() / 86400.0, 1 / 24)
        days_total = (end - start).total_seconds() / 86400.0
        burn_rate = total / days_elapsed
        projected = burn_rate * days_total

        return {
            "generated_at": now.isoformat(timespec="seconds"),
            "period_start": start.date().isoformat(),
            "period_end": (end - timedelta(days=1)).date().isoformat(),
            "budget_usd": budget,
            "total_usd": round(total, 4),
            "offset_usd": offset,
            "pct_used": round(100.0 * total / budget, 2) if budget else 0.0,
            "today_usd": round(today_cost, 4),
            "burn_rate_usd_per_day": round(burn_rate, 4),
            "projected_usd": round(projected, 2),
            "days_left": round(days_total - days_elapsed, 1),
            "tokens": tok,
            "cache_savings_usd": round(cache_savings, 2),
            "by_model": {k: round(v, 4) for k, v in sorted(
                by_model.items(), key=lambda kv: -kv[1])},
            "by_project": {k: round(v, 4) for k, v in sorted(
                by_project.items(), key=lambda kv: -kv[1])[:10]},
            "daily": {k: round(v, 4) for k, v in sorted(daily.items())},
            "entry_count": len(entries),
            "data_found": found_any_dir,
        }


# ---------------------------------------------------------------------------
# CLI report mode
# ---------------------------------------------------------------------------

def print_report(summary):
    s = summary
    bar_len = 30
    frac = min(s["total_usd"] / s["budget_usd"], 1.0) if s["budget_usd"] else 0
    bar = "#" * int(frac * bar_len) + "-" * (bar_len - int(frac * bar_len))
    print(f"\n{APP_NAME} — {s['period_start']} to {s['period_end']}")
    print("=" * 52)
    print(f"  Spend    ${s['total_usd']:.2f} / ${s['budget_usd']:.2f}  "
          f"({s['pct_used']:.1f}%)")
    print(f"  [{bar}]")
    print(f"  Today    ${s['today_usd']:.2f}")
    print(f"  Burn     ${s['burn_rate_usd_per_day']:.2f}/day  "
          f"-> projected ${s['projected_usd']:.2f} by {s['period_end']}")
    t = s["tokens"]
    print(f"  Tokens   in {t['input']:,} | out {t['output']:,} | "
          f"cache w {t['cache_write']:,} / r {t['cache_read']:,}")
    print(f"  Cache reads saved you ~${s['cache_savings_usd']:.2f} "
          f"vs uncached input")
    if s["by_model"]:
        print("  By model:")
        for m, v in list(s["by_model"].items())[:6]:
            print(f"    {m:<40} ${v:.2f}")
    if not s["data_found"]:
        print("\n  WARNING: no Claude Code data directory found.")
        print("  Expected ~/.claude/projects — run Claude Code at least once,")
        print("  or add the right path to extra_claude_dirs in config.json.")
    print()


# ---------------------------------------------------------------------------
# Tkinter widget
# ---------------------------------------------------------------------------

# Colours (Catppuccin-ish dark palette)
C_BG = "#1e1e2e"
C_BG2 = "#313244"
C_FG = "#cdd6f4"
C_DIM = "#9399b2"
C_GREEN = "#a6e3a1"
C_AMBER = "#f9e2af"
C_RED = "#f38ba8"
C_ACCENT = "#89b4fa"


def status_color(frac):
    if frac >= 0.95:
        return C_RED
    if frac >= 0.75:
        return C_AMBER
    return C_GREEN


class Widget:
    def __init__(self, cfg):
        import tkinter as tk
        self.tk = tk
        self.cfg = cfg
        self.scanner = UsageScanner(cfg)
        self.summary = None
        self.alerted = set()
        self.compact = bool(cfg.get("compact_mode"))

        root = tk.Tk()
        self.root = root
        root.title(APP_NAME)
        root.overrideredirect(True)          # frameless
        root.attributes("-topmost", bool(cfg.get("always_on_top", True)))
        try:
            root.attributes("-alpha", float(cfg.get("window_opacity", 0.96)))
        except Exception:
            pass
        root.configure(bg=C_BG)

        self._build_ui()
        self._place_initial()
        self._bind_drag()

        # First scan in the background so the window appears instantly.
        self._refresh_async()
        self._schedule_tick()

    # -- UI construction ---------------------------------------------------

    def _build_ui(self):
        tk = self.tk
        pad = 10
        self.frame = tk.Frame(self.root, bg=C_BG, padx=pad, pady=8)
        self.frame.pack(fill="both", expand=True)

        top = tk.Frame(self.frame, bg=C_BG)
        top.pack(fill="x")
        self.title_lbl = tk.Label(top, text="● " + APP_NAME, bg=C_BG,
                                  fg=C_ACCENT, font=("Segoe UI", 9, "bold"))
        self.title_lbl.pack(side="left")
        close = tk.Label(top, text="✕", bg=C_BG, fg=C_DIM,
                         font=("Segoe UI", 9), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self.root.destroy())

        self.amount_lbl = tk.Label(self.frame, text="$—.—— / $———",
                                   bg=C_BG, fg=C_FG,
                                   font=("Segoe UI", 15, "bold"))
        self.amount_lbl.pack(anchor="w", pady=(2, 0))

        self.pct_lbl = tk.Label(self.frame, text="scanning…", bg=C_BG,
                                fg=C_DIM, font=("Segoe UI", 9))
        self.pct_lbl.pack(anchor="w")

        self.bar = tk.Canvas(self.frame, height=10, bg=C_BG2,
                             highlightthickness=0)
        self.bar.pack(fill="x", pady=(4, 6))

        self.detail_frame = tk.Frame(self.frame, bg=C_BG)
        self.detail_frame.pack(fill="x")
        self.today_lbl = tk.Label(self.detail_frame, text="", bg=C_BG,
                                  fg=C_FG, font=("Segoe UI", 9))
        self.today_lbl.pack(anchor="w")
        self.proj_lbl = tk.Label(self.detail_frame, text="", bg=C_BG,
                                 fg=C_DIM, font=("Segoe UI", 9))
        self.proj_lbl.pack(anchor="w")
        self.status_lbl = tk.Label(self.detail_frame, text="", bg=C_BG,
                                   fg=C_DIM, font=("Segoe UI", 8))
        self.status_lbl.pack(anchor="w", pady=(3, 0))

        if self.compact:
            self.detail_frame.pack_forget()

        # Context menu
        menu = tk.Menu(self.root, tearoff=0, bg=C_BG2, fg=C_FG,
                       activebackground=C_ACCENT, activeforeground=C_BG)
        menu.add_command(label="Refresh now", command=self._refresh_async)
        menu.add_command(label="Details…", command=self._show_details)
        menu.add_command(label="Toggle compact", command=self._toggle_compact)
        menu.add_command(label="Toggle always-on-top",
                         command=self._toggle_topmost)
        menu.add_separator()
        menu.add_command(label="Open config.json", command=self._open_config)
        menu.add_command(label="Exit", command=self.root.destroy)
        self.menu = menu
        for w in (self.frame, self.amount_lbl, self.pct_lbl, self.bar):
            w.bind("<Button-3>", self._popup_menu)

    def _place_initial(self):
        self.root.update_idletasks()
        w = 250 if self.compact else 265
        h = 70 if self.compact else 138
        sw = self.root.winfo_screenwidth()
        self.root.geometry(f"{w}x{h}+{sw - w - 24}+48")

    def _bind_drag(self):
        def start(e):
            self._drag = (e.x_root - self.root.winfo_x(),
                          e.y_root - self.root.winfo_y())

        def move(e):
            dx, dy = self._drag
            self.root.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")

        for w in (self.frame, self.title_lbl, self.amount_lbl, self.pct_lbl):
            w.bind("<Button-1>", start)
            w.bind("<B1-Motion>", move)

    def _popup_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    # -- Actions -----------------------------------------------------------

    def _toggle_compact(self):
        self.compact = not self.compact
        if self.compact:
            self.detail_frame.pack_forget()
        else:
            self.detail_frame.pack(fill="x")
        self._place_resize()

    def _place_resize(self):
        x, y = self.root.winfo_x(), self.root.winfo_y()
        w = 250 if self.compact else 265
        h = 70 if self.compact else 138
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def _toggle_topmost(self):
        cur = bool(self.root.attributes("-topmost"))
        self.root.attributes("-topmost", not cur)

    def _open_config(self):
        try:
            os.startfile(CONFIG_PATH)  # Windows
        except AttributeError:
            import subprocess
            subprocess.Popen(["xdg-open", CONFIG_PATH])
        except OSError:
            pass

    def _show_details(self):
        tk = self.tk
        s = self.summary
        if not s:
            return
        win = tk.Toplevel(self.root)
        win.title(f"{APP_NAME} — details")
        win.configure(bg=C_BG)
        win.attributes("-topmost", True)
        txt = tk.Text(win, bg=C_BG, fg=C_FG, insertbackground=C_FG,
                      font=("Consolas", 9), width=58, height=24,
                      relief="flat", padx=10, pady=10)
        txt.pack(fill="both", expand=True)
        lines = [
            f"Period    {s['period_start']} → {s['period_end']}",
            f"Spend     ${s['total_usd']:.2f} of ${s['budget_usd']:.2f}"
            f"  ({s['pct_used']:.1f}%)",
            f"Today     ${s['today_usd']:.2f}",
            f"Burn      ${s['burn_rate_usd_per_day']:.2f}/day → projected"
            f" ${s['projected_usd']:.2f}",
            f"Cache reads saved ≈ ${s['cache_savings_usd']:.2f}",
            "",
            "Tokens this period:",
            f"  input       {s['tokens']['input']:>14,}",
            f"  output      {s['tokens']['output']:>14,}",
            f"  cache write {s['tokens']['cache_write']:>14,}",
            f"  cache read  {s['tokens']['cache_read']:>14,}",
            "",
            "By model:",
        ]
        for m, v in s["by_model"].items():
            lines.append(f"  {m:<42} ${v:>8.2f}")
        lines.append("")
        lines.append("By project (top 10):")
        for p, v in s["by_project"].items():
            lines.append(f"  {p[:42]:<42} ${v:>8.2f}")
        lines.append("")
        lines.append("Daily:")
        for d, v in list(s["daily"].items())[-14:]:
            lines.append(f"  {d}  ${v:>8.2f}")
        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")

    # -- Refresh loop --------------------------------------------------------

    def _schedule_tick(self):
        interval = max(15, int(self.cfg.get("refresh_seconds", 60))) * 1000
        self.root.after(interval, self._tick)

    def _tick(self):
        self._refresh_async()
        self._schedule_tick()

    def _refresh_async(self):
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self):
        try:
            summary = self.scanner.scan()
        except Exception as exc:  # never kill the widget on a parse error
            summary = {"error": str(exc)}
        try:
            self.root.after(0, lambda: self._apply(summary))
        except RuntimeError:
            pass  # window closed mid-scan

    def _apply(self, summary):
        if "error" in summary:
            self.status_lbl.config(text=f"error: {summary['error'][:40]}")
            return
        self.summary = summary
        s = summary
        budget = s["budget_usd"]
        frac = s["total_usd"] / budget if budget else 0.0
        col = status_color(frac)

        self.amount_lbl.config(
            text=f"${s['total_usd']:.2f} / ${budget:.0f}", fg=col)
        self.pct_lbl.config(
            text=f"{s['pct_used']:.1f}% used · {s['days_left']:.0f} days left")

        self.bar.delete("all")
        bw = self.bar.winfo_width() or 240
        fill = int(min(frac, 1.0) * bw)
        if fill > 0:
            self.bar.create_rectangle(0, 0, fill, 12, fill=col, width=0)

        over = s["projected_usd"] > budget
        self.today_lbl.config(
            text=f"Today ${s['today_usd']:.2f} · "
                 f"burn ${s['burn_rate_usd_per_day']:.2f}/day")
        self.proj_lbl.config(
            text=f"Projected ${s['projected_usd']:.0f} by {s['period_end']}"
                 + ("  ⚠ over budget" if over else "  ✓ on track"),
            fg=C_AMBER if over else C_DIM)

        now_txt = datetime.now().strftime("%H:%M")
        if not s["data_found"]:
            self.status_lbl.config(
                text="No ~/.claude/projects found — see config", fg=C_RED)
        else:
            self.status_lbl.config(
                text=f"Updated {now_txt} · {s['entry_count']} messages · "
                     f"saved ${s['cache_savings_usd']:.0f} via cache",
                fg=C_DIM)

        self._maybe_alert(frac)

    def _maybe_alert(self, frac):
        thresholds = sorted(self.cfg.get("alert_thresholds", []))
        period = self.summary["period_start"]
        for th in thresholds:
            key = (period, th)
            if frac >= th and key not in self.alerted:
                self.alerted.add(key)
                self._beep()
                self.title_lbl.config(
                    text=f"● {int(th * 100)}% of budget used!",
                    fg=C_RED if th >= 0.9 else C_AMBER)
                self.root.after(15000, lambda: self.title_lbl.config(
                    text="● " + APP_NAME, fg=C_ACCENT))

    @staticmethod
    def _beep():
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        except Exception:
            try:
                print("\a", end="", flush=True)
            except Exception:
                pass

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=APP_NAME)
    ap.add_argument("--report", action="store_true",
                    help="print a text summary and exit")
    ap.add_argument("--json", action="store_true",
                    help="print the summary as JSON and exit")
    args = ap.parse_args()

    cfg = load_config()

    if args.report or args.json:
        summary = UsageScanner(cfg).scan()
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            print_report(summary)
        return

    try:
        import tkinter  # noqa: F401
    except ImportError:
        sys.stderr.write(
            "tkinter is not available in this Python. On Windows, install\n"
            "Python from python.org (tkinter is included). Meanwhile you can\n"
            "still use:  python token_widget.py --report\n")
        sys.exit(1)

    Widget(cfg).run()


if __name__ == "__main__":
    main()
