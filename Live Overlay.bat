@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Not installed yet - running setup first...
    call setup.bat || goto :fail
)
rem pythonw: no terminal window. The control panel shows what's going on; the log is outputs\live.log.
rem Starting it again while it runs just brings the control panel back.
start "" ".venv\Scripts\pythonw.exe" live.py
exit /b 0
:fail
echo.
echo Something went wrong - see the messages above.
pause
