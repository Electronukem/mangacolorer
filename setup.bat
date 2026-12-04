@echo off
rem One-time setup. Re-run any time to repair. Everything installs inside this folder.
cd /d "%~dp0"
title Manga Colorizer setup
echo Manga Colorizer setup
echo This downloads about 30 GB (programs and AI models) and can take an hour or more.
echo You can stop it any time and run it again later: it picks up where it left off.
echo.

rem --- 0. What it needs: Python 3.12 (with the py launcher) and Git. Also look in their standard install
rem     folders, in case this window's PATH doesn't have them yet (e.g. installed a moment ago).
set "PATH=%PATH%;%LOCALAPPDATA%\Programs\Python\Launcher;%SystemRoot%;%ProgramFiles%\Git\cmd"
py -3.12 --version >nul 2>nul
if errorlevel 1 (
    echo Python 3.12 is missing. Install it from https://www.python.org/downloads/release/python-31210/
    echo ^(the "Windows installer 64-bit"^), then run this setup again.
    goto :fail
)
where git >nul 2>nul
if errorlevel 1 (
    echo Git is missing. Install it from https://git-scm.com/download/win ^(the default options are fine^),
    echo then run this setup again.
    goto :fail
)

rem --- 1. Colorizer + web app + live overlay (.venv)
if not exist ".venv\Scripts\python.exe" py -3.12 -m venv .venv || goto :fail
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128 || goto :fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
".venv\Scripts\python.exe" download_models.py --hq || goto :fail

rem --- 2. Japanese/Chinese -> English translator (manga-image-translator, its own pinned .venv-mit; translation models download on first use)
if not exist "mit\server\main.py" git clone --depth 1 https://github.com/zyddnys/manga-image-translator.git mit || goto :fail
if not exist ".venv-mit\Scripts\python.exe" py -3.12 -m venv .venv-mit || goto :fail
".venv-mit\Scripts\python.exe" -m pip install --upgrade pip
".venv-mit\Scripts\python.exe" -m pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu130 || goto :fail
".venv-mit\Scripts\python.exe" -m pip install -r mit\requirements.txt --extra-index-url https://download.pytorch.org/whl/cu130 || goto :fail
rem CUDA 12 cuBLAS for CTranslate2, so the translation models can run on the GPU (~10x faster); optional
".venv-mit\Scripts\python.exe" -m pip install nvidia-cublas-cu12==12.9.2.10 || echo GPU translation not available, translation will use the CPU.

rem --- 3. Desktop shortcut "Live Manga Overlay" (starts it without a console window; not fatal if it fails)
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Live Manga Overlay.lnk')); $s.TargetPath='%CD%\.venv\Scripts\pythonw.exe'; $s.Arguments='live.py'; $s.WorkingDirectory='%CD%'; $s.IconLocation='%CD%\assets\live_overlay.ico,0'; $s.Description='Colorize and translate manga on your reading monitor'; $s.Save()" && echo Desktop shortcut created: Live Manga Overlay

echo.
title Manga Colorizer setup - done
echo Setup complete. Double-click "Live Manga Overlay" on your desktop to start.
pause
exit /b 0

:fail
title Manga Colorizer setup - failed
echo.
echo Setup did not finish. Read the messages above, fix the problem, then run setup.bat again.
pause
exit /b 1
