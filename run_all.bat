@echo off
echo Starting everything...

start "Backend" cmd /k "cd /d %~dp0 && call venv\Scripts\activate && uvicorn app.main:app --reload"
timeout /t 3 /nobreak >nul
start "Frontend" cmd /k "cd /d %~dp0EgyTraffic-Connected\frontend && python -m http.server 5501 --bind 127.0.0.1"
timeout /t 2 /nobreak >nul
start "Simulator" cmd /k "cd /d %~dp0 && call venv\Scripts\activate && python simulate_ambulance.py"
start "Browser" cmd /c "start http://127.0.0.1:5501/map.html"

echo All started! Check the opened windows.