# Ambulance AI Backend

Backend for an AI system that detects ambulances at traffic lights and logs events.

## Features
- User signup / login with JWT auth
- Role-based access (user / admin)
- Log ambulance detection events (time, location, image, confidence)
- Generate PDF and Excel reports
- Email reports to admin
- Arabic support in PDF reports

## Tech Stack
- FastAPI
- SQLAlchemy + SQLite
- JWT (python-jose) + bcrypt (passlib)
- ReportLab (PDF) + openpyxl (Excel)
- arabic-reshaper + python-bidi (Arabic in PDF)
- SMTP (Gmail) for email delivery

## Setup

### 1. Clone and create venv
```bash
git clone https://github.com/Mariam-Elgzar/ambulance_backend.git
cd ambulance_backend
python -m venv venv
venv\Scripts\activate      # Windows
# source venv/bin/activate # Mac/Linux
```

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure environment
```bash
copy .env.example .env
# then edit .env and fill in your SMTP credentials
```

### 4. Add Arabic font
Download `Amiri-Regular.ttf` from https://github.com/aliftype/amiri/releases
and place it in `fonts/Amiri-Regular.ttf`.

### 5. Run the server
```bash
uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000/docs

## API Endpoints
- `POST /auth/signup`
- `POST /auth/login`
- `GET  /auth/me`
- `POST /events/`
- `GET  /events/`
- `GET  /reports/summary`
- `GET  /reports/download/pdf`
- `GET  /reports/download/excel`
- `POST /reports/send-email`

## Making a user admin
```bash
python make_admin.py admin@test.com
```

## Seed fake data (for testing)
```bash
python seed_fake_data.py
```