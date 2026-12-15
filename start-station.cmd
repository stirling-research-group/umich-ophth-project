@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "backend=%~dp0station-service"
set "frontend=%~dp0resident-interface"

if not exist "%backend%\.venv\Scripts\python.exe" (
    echo The station-service Python environment is missing.
    echo Follow the Quick start in README.md, then run this launcher again.
    goto :setup_error
)
where.exe /q npm.cmd
if errorlevel 1 (
    echo npm.cmd was not found on PATH. Install Node.js with npm, then reopen the launcher.
    goto :setup_error
)
if not exist "%frontend%\node_modules\.bin\vite.cmd" (
    echo Frontend dependencies are missing. Run npm.cmd ci in resident-interface first.
    goto :setup_error
)

if not defined AUTH_ALLOW_INSECURE_LOCAL_HTTP set "AUTH_ALLOW_INSECURE_LOCAL_HTTP=1"
if not defined OPENPOSE_BACKEND set "OPENPOSE_BACKEND=wsl"

start "Station backend - 8000" /d "%backend%" "%ComSpec%" /d /k .venv\Scripts\python.exe -m uvicorn app:app --reload --host 127.0.0.1 --port 8000
if errorlevel 1 exit /b 1
start "Station frontend - 5173" /d "%frontend%" "%ComSpec%" /d /k npm.cmd run dev -- --host 127.0.0.1 --port 5173
if errorlevel 1 exit /b 1

set "mobile_url="
set "gateway="
pushd "%backend%"
for /f "delims=" %%u in ('.venv\Scripts\python.exe mobile_gateway.py --url') do set "mobile_url=%%u"
if exist "station-lan.pem" if exist "station-lan-key.pem" (
    start "Mobile HTTPS gateway - 8443" "%ComSpec%" /d /k .venv\Scripts\python.exe mobile_gateway.py
    set "gateway=started"
)
popd

echo.
echo Desktop UI:       http://127.0.0.1:5173
echo Internal FastAPI: http://127.0.0.1:8000
if defined gateway (
    echo Mobile API:       %mobile_url%
) else (
    echo Mobile API:       NOT STARTED - no TLS certificate. From station-service run:
    echo                   .venv\Scripts\python.exe mobile_gateway.py --make-cert
)
echo.
echo Open the desktop UI when the servers are ready.
echo To stop the station, press Ctrl+C in each server window.
exit /b 0

:setup_error
pause
exit /b 1
