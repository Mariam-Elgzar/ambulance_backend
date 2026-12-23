@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo Starting EgyTraffic AI - Ambulance Route Simulator
echo (Development/Testing Only - marks events is_simulated=True)
echo ==================================================

set "PYTHON_EXE="
where python >nul 2>nul
if %errorlevel%==0 (
    python -c "import requests" >nul 2>nul
    if %errorlevel%==0 set "PYTHON_EXE=python"
)

if "%PYTHON_EXE%"=="" (
    if exist "%LOCALAPPDATA%\anaconda3\Scripts\activate.bat" (
        call "%LOCALAPPDATA%\anaconda3\Scripts\activate.bat" base
        set "PYTHON_EXE=python"
    ) else if exist "%USERPROFILE%\anaconda3\Scripts\activate.bat" (
        call "%USERPROFILE%\anaconda3\Scripts\activate.bat" base
        set "PYTHON_EXE=python"
    )
)

if "%PYTHON_EXE%"=="" (
    echo [ERROR] Could not find Python with requests installed.
    pause
    exit /b 1
)

%PYTHON_EXE% simulate_ambulance.py
pause
