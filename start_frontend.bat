@echo off
setlocal
cd /d "%~dp0EgyTraffic-Connected\frontend"

echo ==================================================
echo Starting EgyTraffic AI - Live Map Frontend (HTTP)
echo URL: http://127.0.0.1:5501/map.html
echo ==================================================

set "PYTHON_EXE="
where python >nul 2>nul
if %errorlevel%==0 (
    python --version >nul 2>nul
    if %errorlevel%==0 set "PYTHON_EXE=python"
)

if "%PYTHON_EXE%"=="" (
    if exist "%LOCALAPPDATA%\anaconda3\python.exe" (
        set "PYTHON_EXE=%LOCALAPPDATA%\anaconda3\python.exe"
    ) else if exist "%USERPROFILE%\anaconda3\python.exe" (
        set "PYTHON_EXE=%USERPROFILE%\anaconda3\python.exe"
    )
)

if "%PYTHON_EXE%"=="" (
    echo [ERROR] Python executable not found.
    pause
    exit /b 1
)

echo [INFO] Serving static frontend on http://127.0.0.1:5501
"%PYTHON_EXE%" -m http.server 5501 --bind 127.0.0.1
pause
