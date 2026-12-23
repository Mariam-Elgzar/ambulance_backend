@echo off
echo Starting Backend...
cd /d %~dp0
call venv\Scripts\activate
uvicorn app.main:app --reload