@echo off
title Live Manga Overlay
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Not installed yet - running setup first...
    call setup.bat || goto :fail
)
echo Live Manga Overlay is starting. Look for the rainbow icon in the system tray.
echo   Ctrl+Alt+C overlay on/off    Ctrl+Alt+T translation on/off
echo   Ctrl+Alt+H high-quality this screen    Ctrl+Alt+A pick reading area    Ctrl+Alt+Q quit
echo You can minimize this window. Closing it stops the overlay.
".venv\Scripts\python.exe" live.py
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo Something went wrong - see the messages above.
pause
