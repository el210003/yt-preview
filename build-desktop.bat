@echo off
setlocal
cd /d "%~dp0"

title Build YouTube Title Browser (desktop)

echo Installing desktop build dependencies...
python -m pip install --quiet -r requirements-desktop.txt pyinstaller
if errorlevel 1 (
    echo Failed to install desktop build dependencies.
    pause
    exit /b 1
)

echo Building dist\YouTubeTitleBrowser.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name YouTubeTitleBrowser ^
    --add-data "static;static" ^
    desktop.py
if errorlevel 1 (
    echo Build failed.
    pause
    exit /b 1
)

echo Done: dist\YouTubeTitleBrowser.exe
pause
