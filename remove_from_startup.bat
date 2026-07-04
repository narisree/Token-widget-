@echo off
rem Removes the widget from your per-user startup.
set "TARGET=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ClaudeTokenWidget.bat"
if exist "%TARGET%" (
    del "%TARGET%"
    echo Removed from startup.
) else (
    echo Widget was not in startup.
)
pause
