# EgyTraffic + Ambulance Backend (local setup)

This folder contains the connected frontend and FastAPI backend.

## Start the backend (PowerShell)

Open PowerShell in `backend` and run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

Keep this window open. API docs: http://127.0.0.1:8000/docs

Create an account with `POST /auth/signup` (full_name, email, password).

## Start the frontend

Open a second PowerShell in `frontend` and run:

```powershell
py -m http.server 5501 --bind 127.0.0.1
```

Keep this window open. Login page: http://127.0.0.1:5501/login.html

The frontend is configured to send login requests to `http://127.0.0.1:8000/auth/login` and then fetch the account from `/auth/me`.

## Email reports

Email settings are intentionally blank in `backend/app/config.py`. If email reports are needed, copy `.env.example` to `.env` and fill in the settings locally. Never place SMTP credentials in frontend files.
