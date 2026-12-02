@echo off
title Manga Colorizer
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo First run: installing. This takes a few minutes...
    call setup.bat || goto :fail
)
echo Starting Manga Colorizer... your browser will open at http://127.0.0.1:7860
echo Close this window to stop it.
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo Something went wrong - see the messages above.
pause
