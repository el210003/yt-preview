@echo off
setlocal

rem --- Port to stop: stop.bat [port] (default: 8000, same as start.bat) ---
set "PORT=%~1"
if "%PORT%"=="" set "PORT=8000"

rem --- Find the process listening on that port ---
set "PID="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "(Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1).OwningProcess"`) do set "PID=%%P"

if not defined PID (
    echo Nothing is listening on port %PORT%.
    exit /b 0
)

rem --- Refuse to kill anything that is not Python ---
set "NAME="
for /f "usebackq tokens=1 delims=," %%N in (`tasklist /FI "PID eq %PID%" /FO CSV /NH 2^>nul`) do set "NAME=%%~N"
echo %NAME% | findstr /I /B "python" >nul
if errorlevel 1 (
    echo Port %PORT% is held by %NAME% ^(PID %PID%^), not Python. Not killing it.
    exit /b 1
)

rem --- Stop it ---
taskkill /PID %PID% /F >nul
if errorlevel 1 (
    echo Failed to stop PID %PID%.
    exit /b 1
)

rem --- Confirm the port is free ---
powershell -NoProfile -Command "Start-Sleep -Milliseconds 500; if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { exit 1 } else { exit 0 }"
if errorlevel 1 (
    echo Stopped PID %PID%, but port %PORT% is still in use.
    exit /b 1
)

echo Stopped %NAME% ^(PID %PID%^) on port %PORT%.
exit /b 0
