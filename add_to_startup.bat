@echo off
rem Makes the widget start automatically when you log in.
rem Uses your PER-USER Startup folder - no admin rights required.
setlocal
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "TARGET=%STARTUP%\ClaudeTokenWidget.bat"

> "%TARGET%" echo @echo off
>> "%TARGET%" echo start "" pythonw "%~dp0token_widget.py"

if exist "%TARGET%" (
    echo Added to startup: %TARGET%
    echo The widget will launch automatically at next login.
) else (
    echo Could not write to the Startup folder. Your IT policy may block
    echo this - you can still launch the widget manually via TokenWidget.bat
)
pause
