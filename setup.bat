@echo off
rem One-time setup. Re-run any time to repair. Everything installs inside this folder.
cd /d "%~dp0"

rem --- 1. Colorizer + web app + live overlay (.venv)
if not exist ".venv\Scripts\python.exe" python -m venv .venv || exit /b 1
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128 || exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements.txt || exit /b 1
".venv\Scripts\python.exe" download_models.py --hq || exit /b 1

rem --- 2. Japanese/Chinese -> English translator (manga-image-translator, its own pinned .venv-mit; translation models download on first use)
if not exist "mit\server\main.py" git clone --depth 1 https://github.com/zyddnys/manga-image-translator.git mit || exit /b 1
if not exist ".venv-mit\Scripts\python.exe" py -3.12 -m venv .venv-mit || exit /b 1
".venv-mit\Scripts\python.exe" -m pip install --upgrade pip
".venv-mit\Scripts\python.exe" -m pip install torch==2.14.1 torchvision==0.29.1 --index-url https://download.pytorch.org/whl/cu130 || exit /b 1
".venv-mit\Scripts\python.exe" -m pip install -r mit\requirements.txt --extra-index-url https://download.pytorch.org/whl/cu130 || exit /b 1
rem --- 3. Desktop shortcut "Live Manga Overlay" (starts it without a console window; not fatal if it fails)
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Live Manga Overlay.lnk')); $s.TargetPath='%CD%\.venv\Scripts\pythonw.exe'; $s.Arguments='live.py'; $s.WorkingDirectory='%CD%'; $s.IconLocation='%CD%\assets\live_overlay.ico,0'; $s.Description='Colorize and translate manga on your reading monitor'; $s.Save()" && echo Desktop shortcut created: Live Manga Overlay

echo Setup complete.
