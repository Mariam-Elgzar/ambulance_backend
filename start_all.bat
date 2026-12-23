@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo EgyTraffic AI - Starting All Components
echo Order: 1) Backend -> 2) Frontend -> 3) Simulator
echo ==================================================

netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul 2>nul
if %errorlevel%==0 (
    echo [INFO] Backend already listening on port 8000 - skipping duplicate launch.
) else (
    echo [1/3] Launching Backend...
    start "EgyTraffic Backend (8000)" cmd /k "cd /d "%~dp0" && call start_backend.bat"
    timeout /t 4 /nobreak >nul
)

netstat -ano | findstr ":5501 " | findstr "LISTENING" >nul 2>nul
if %errorlevel%==0 (
    echo [INFO] Frontend already listening on port 5501 - skipping duplicate launch.
) else (
    echo [2/3] Launching Frontend...
    start "EgyTraffic Frontend (5501)" cmd /k "cd /d "%~dp0" && call start_frontend.bat"
    timeout /t 2 /nobreak >nul
)

echo [3/3] Launching Ambulance Route Simulator...
start "EgyTraffic Simulator" cmd /k "cd /d "%~dp0" && call start_ambulance_simulator.bat"

start "" "http://127.0.0.1:5501/map.html"
echo.
echo All components started! Close each CMD window (or press Ctrl+C inside it) to stop.
