import os
import sys
import tempfile
from pathlib import Path

# Configure isolated test environment BEFORE importing app modules
_TEST_TMP_DIR = tempfile.mkdtemp(prefix="ambulance_test_")
_TEST_DB_PATH = Path(_TEST_TMP_DIR) / "test_ambulance.db"
_TEST_UPLOAD_DIR = Path(_TEST_TMP_DIR) / "uploads"
_TEST_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

os.environ["ENVIRONMENT"] = "test"
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB_PATH.as_posix()}"
os.environ["SECRET_KEY"] = "pytest-jwt-secret-key-at-least-32-chars"
os.environ["AI_API_KEY"] = "pytest-ai-secret-key"
os.environ["KAFKA_ENABLED"] = "false"
os.environ["ENABLE_SIMULATION"] = "false"
os.environ["UPLOAD_DIR"] = str(_TEST_UPLOAD_DIR)
os.environ["SMTP_USER"] = "noreply@test.local"
os.environ["SMTP_PASSWORD"] = "test-smtp-pass"
os.environ["ADMIN_EMAIL"] = "admin@test.local"
os.environ["YELLOW_CLEARANCE_SECONDS"] = "4"
os.environ["ALL_RED_CLEARANCE_SECONDS"] = "2"
os.environ["STALE_AMBULANCE_SECONDS"] = "30"
os.environ["MIN_AI_CONFIDENCE"] = "0.6"
os.environ["EVENT_DEDUP_SECONDS"] = "15"

import pytest
from fastapi.testclient import TestClient

from app import auth, models
from app.database import Base, SessionLocal, engine
from app.main import app
from app.realtime import ai_monitor, camera_frame_hub


@pytest.fixture(autouse=True)
def clean_db():
    """Reset all tables and in-memory monitor state before each test."""
    Base.metadata.create_all(bind=engine)
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
        if engine.dialect.name == "sqlite":
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    ai_monitor.reset()
    camera_frame_hub.reset()
    yield


@pytest.fixture()
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def ai_headers():
    return {"X-API-Key": os.environ["AI_API_KEY"]}


@pytest.fixture()
def admin_token(db):
    user = models.User(
        full_name="Test Admin",
        email="admin@test.local",
        hashed_password=auth.hash_password("Admin1234"),
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return auth.create_access_token({"sub": str(user.id), "role": user.role})


@pytest.fixture()
def user_token(db):
    user = models.User(
        full_name="Normal User",
        email="user@test.local",
        hashed_password=auth.hash_password("User1234"),
        role="user",
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return auth.create_access_token({"sub": str(user.id), "role": user.role})
