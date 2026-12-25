@echo off
setlocal
cd /d "%~dp0"

title YouTube Title Browser

rem --- Create virtual environment if missing ---
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create virtual environment. Is Python 3.10+ installed and on PATH?
        pause
        exit /b 1
    )
)

rem --- Install dependencies ---
echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo Failed to install dependencies.
    pause
    exit /b 1
)

rem --- Run the app ---
echo Starting YouTube Title Browser at http://127.0.0.1:8000 ...
start "" "http://127.0.0.1:8000"
".venv\Scripts\python.exe" app.py

pause