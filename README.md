# Claude Code Token Budget Widget

A small, always-on-top desktop widget that shows how much of your monthly
Claude Code budget (default **$500/month**) you've used — built for locked-down
work laptops.

```
● Claude Code Budget            ✕
$123.45 / $500          24.7% used
[████████░░░░░░░░░░░░░░░░░░░░]
Today $8.20 · burn $4.12/day
Projected $132 by Jul 31  ✓ on track
Updated 14:02 · 1,204 messages
```

## Why this is safe for a work laptop

| Concern | How it's handled |
|---|---|
| Admin rights | **Not needed.** Nothing is installed; it's one Python script. |
| API keys / credentials | **None used.** It never talks to any network service. |
| Where the data comes from | Claude Code itself logs every message's token usage to `%USERPROFILE%\.claude\projects\*\*.jsonl`. The widget only *reads* those local files. |
| New software | Uses the Python you already have (tkinter ships with the python.org installer). Zero pip packages. |
| Auto-start | Optional, via your **per-user** Startup folder (no registry, no admin). |

## Requirements

- Python 3.8+ on the laptop (`python --version` to check). If Claude Code is
  set up, you very likely have it.
- Claude Code has been run at least once on this machine (so
  `%USERPROFILE%\.claude\projects` exists).

## Quick start

1. Copy this folder anywhere (e.g. `C:\Users\you\claude-widget`).
2. Double-click **`TokenWidget.bat`** → the widget appears in the top-right
   corner.
3. Drag it anywhere. Right-click it for the menu (refresh, details,
   compact mode, exit).

No window? Run `python token_widget.py --report` in a terminal to see the
summary and any warnings (e.g. Claude data directory not found).

### Auto-start at login (optional)

Double-click **`add_to_startup.bat`**. It writes a tiny launcher into your
per-user Startup folder — no admin rights needed. Undo with
`remove_from_startup.bat`.

### Terminal-only mode

If your laptop blocks GUI apps or you just want a quick check:

```
python token_widget.py --report    # human-readable summary
python token_widget.py --json      # for scripts/dashboards
```

## Configuration — `config.json`

Created next to the script on first run. Right-click the widget →
*Open config.json*. Restart the widget after editing.

| Key | Default | Meaning |
|---|---|---|
| `monthly_budget_usd` | `500` | Your monthly budget. |
| `reset_day` | `1` | Day of month the budget resets (match your billing cycle). |
| `refresh_seconds` | `60` | How often the widget rescans the logs. |
| `manual_offset_usd` | `0` | Add spend from other machines (this widget only sees *this* laptop's logs). |
| `alert_thresholds` | `[0.5, 0.8, 0.95]` | Beep + banner when crossing 50% / 80% / 95%. |
| `window_opacity` | `0.96` | 0–1 window transparency. |
| `compact_mode` | `false` | Start in the small two-line view. |
| `extra_claude_dirs` | `[]` | Additional `projects` directories to scan. |
| `pricing` | current API rates | USD per **million** tokens, matched by substring on the model id. Edit if pricing changes. |

### How cost is calculated

Each assistant message in the logs records `input_tokens`, `output_tokens`,
`cache_creation_input_tokens` and `cache_read_input_tokens`. The widget prices
them with Anthropic API rates (which is what Enterprise usage-based billing
tracks):

| Model family | Input $/MTok | Output $/MTok |
|---|---|---|
| Opus 4.6 / 4.7 / 4.8 | 5.00 | 25.00 |
| Sonnet (4.x / 5) | 3.00 | 15.00 |
| Haiku 4.5 | 1.00 | 5.00 |

Cache writes bill at **1.25×** input price (5-min TTL) or **2×** (1-hour TTL);
cache reads at **0.1×**. The widget also shows how much money prompt caching
saved you — usually a lot.

> **Accuracy note:** this mirrors your true metered spend closely, but the
> official number is whatever Anthropic's billing shows your org admin. Treat
> the widget as an early-warning gauge, not an invoice. Also note it only sees
> usage from **this machine** — use `manual_offset_usd` if you also use Claude
> Code elsewhere.

## Features

- **Budget gauge** — $ used vs budget, % and color-coded bar
  (green → amber ≥75% → red ≥95%).
- **Burn rate & forecast** — projected end-of-month spend, flags "over budget"
  early so you can pace yourself.
- **Today's spend** — see what the current day is costing.
- **Threshold alerts** — one-time beep + banner at 50/80/95% of budget.
- **Details window** (right-click → Details) — per-model breakdown, per-project
  top-10, token totals, cache savings, last-14-days daily spend.
- **Compact mode** — two-line mini view for small screens.
- **CLI/JSON output** — pipe into anything (Excel, PowerShell, a status bar).

## Troubleshooting

| Symptom | Fix |
|---|---|
| "No ~/.claude/projects found" | Run Claude Code once, or add the correct path to `extra_claude_dirs`. If you use `CLAUDE_CONFIG_DIR`, the widget picks it up automatically. |
| Widget shows $0 but you've used Claude Code today | Check `reset_day` — if your billing period started recently, that's correct. Also verify logs exist: `dir %USERPROFILE%\.claude\projects`. |
| `pythonw` not found | Use `python token_widget.py` (a console window will accompany it), or reinstall Python from python.org with default options. |
| tkinter missing (company-packaged Python) | Use `--report` / `--json` mode, or ask IT for the standard python.org build. |
| Startup script blocked by policy | Just launch `TokenWidget.bat` manually, or pin it to the taskbar. |

## Ideas / roadmap

Possible next features (open an issue or ask Claude to add them):

- **Weekly email/Teams summary** — pipe `--json` into Power Automate.
- **Sparkline chart** of the last 30 days in the details window.
- **Claude Code statusline integration** — show `$123/$500` inside Claude
  Code's own status bar using the same engine.
- **Multi-device merge** — sync each machine's `--json` output to OneDrive and
  sum them.
- **Org-level view** — if your admin gives you an Anthropic Admin API key, the
  Usage & Cost API can show true org spend (needs network + key, so it's off
  by default here).
