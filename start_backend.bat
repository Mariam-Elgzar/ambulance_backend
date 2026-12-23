@echo off
setlocal
cd /d "%~dp0"

echo ==================================================
echo Starting EgyTraffic AI - FastAPI Backend
echo ==================================================

if not exist ".env" (
    if exist ".env.example" (
        echo [WARN] .env not found. Copying .env.example to .env ...
        copy /Y ".env.example" ".env" >nul
    ) else (
        echo [ERROR] Neither .env nor .env.example found in %~dp0
        pause
        exit /b 1
    )
)

set "PYTHON_EXE="
where python >nul 2>nul
if %errorlevel%==0 (
    python -c "import uvicorn, fastapi" >nul 2>nul
    if %errorlevel%==0 set "PYTHON_EXE=python"
)

if "%PYTHON_EXE%"=="" (
    if exist "%LOCALAPPDATA%\anaconda3\Scripts\activate.bat" (
        call "%LOCALAPPDATA%\anaconda3\Scripts\activate.bat" base
        set "PYTHON_EXE=python"
    ) else if exist "%USERPROFILE%\anaconda3\Scripts\activate.bat" (
        call "%USERPROFILE%\anaconda3\Scripts\activate.bat" base
        set "PYTHON_EXE=python"
    ) else if exist "%~dp0venv\Scripts\activate.bat" (
        call "%~dp0venv\Scripts\activate.bat"
        set "PYTHON_EXE=python"
    )
)

if "%PYTHON_EXE%"=="" (
    echo [ERROR] Could not find Python with uvicorn/fastapi installed.
    echo Open Anaconda Prompt and run: conda activate base
    pause
    exit /b 1
)

echo [INFO] Running: %PYTHON_EXE% -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
%PYTHON_EXE% -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
pause
