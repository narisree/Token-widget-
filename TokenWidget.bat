@echo off
rem Launches the Claude Code budget widget with no console window.
rem Double-click this file, or put a shortcut to it wherever you like.
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0token_widget.py"
) else (
    rem Fall back to python.exe (a console window will appear)
    start "" python "%~dp0token_widget.py"
)
