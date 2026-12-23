import os
import secrets
from functools import lru_cache
from typing import List
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # === Environment ===
    ENVIRONMENT: str = "development"  # development | production | test
    LOG_LEVEL: str = "INFO"

    # === Security / JWT ===
    SECRET_KEY: str = "replace-with-a-strong-random-64-char-secret"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # === CORS ===
    CORS_ORIGINS: str = (
        "http://localhost:3000,http://localhost:5173,"
        "http://127.0.0.1:3000,http://127.0.0.1:5173,"
        "http://127.0.0.1:5501,http://localhost:5501,"
        "http://127.0.0.1:5500,http://localhost:5500"
    )

    # === Database ===
    DATABASE_URL: str = "sqlite:///./ambulance.db"
    SQLSERVER_SYNC_ON_STARTUP: bool = False

    # === SMTP / Email (operational & AI alerts) ===
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = "alaamarym7@gmail.com"
    SMTP_PASSWORD: str = "nilyqwrgafdezofo"
    ADMIN_EMAIL: str = "mariamelgzar7234113@gmail.com"
    ALERT_EMAIL_COOLDOWN_SECONDS: int = 300

    # === AI Integration ===
    AI_API_KEY: str = "sk-ai-ambulance-2024-secret-key-change-me"
    MIN_AI_CONFIDENCE: float = 0.60
    EVENT_DEDUP_SECONDS: int = 15
    MAX_EVENT_AGE_SECONDS: int = 120
    AI_OFFLINE_THRESHOLD_SECONDS: int = 45

    # === Traffic Signal Safety & Timing ===
    APPROACH_DISTANCE_METERS: float = 500.0
    # Legacy name kept for compatibility; intersection exit uses INTERSECTION_EXIT_RADIUS_METERS.
    PASS_THROUGH_DISTANCE_METERS: float = 300.0
    CROSSING_FALLBACK_DISTANCE_METERS: float = 50.0
    HEADING_TOLERANCE_DEGREES: float = 65.0
    YELLOW_CLEARANCE_SECONDS: int = 4
    ALL_RED_CLEARANCE_SECONDS: int = 2
    NORMAL_RED_FALLBACK_SECONDS: int = 45
    MAX_EMERGENCY_GREEN_SECONDS: int = 180
    MIN_EMERGENCY_GREEN_SECONDS: int = 60
    # Hard ceiling for a single emergency operation, measured from activation.
    MAX_EMERGENCY_OPERATION_SECONDS: int = 180
    STALE_AMBULANCE_SECONDS: int = 30
    # Grace period after detection is lost while the ambulance is still inside the intersection.
    EMERGENCY_LOST_GRACE_SECONDS: int = 10
    # How long to hold the emergency green after the vehicle is confirmed inside.
    EMERGENCY_HOLD_SECONDS: int = 20
    # Geofence used to confirm the ambulance entered the intersection.
    INTERSECTION_ENTRY_RADIUS_METERS: float = 60.0
    # Geofence used to confirm the ambulance left on the downstream side.
    INTERSECTION_EXIT_RADIUS_METERS: float = 140.0
    # Minimum closest-approach distance that counts as approach evidence when pings are sparse.
    PASSAGE_CONFIRM_RADIUS_METERS: float = 150.0
    # Bearing tolerance for "downstream side of the intersection".
    PASSAGE_BEARING_TOLERANCE_DEGREES: float = 90.0
    # Do not immediately recreate an operation for a vehicle already past the light.
    REAPPROACH_COOLDOWN_SECONDS: int = 60
    ENABLE_SIMULATION: bool = False

    # === Pedestrian-Aware Priority ===
    PEDESTRIAN_PHASE_SECONDS: int = 40
    PEDESTRIAN_MIN_SECONDS: int = 15
    PEDESTRIAN_MAX_SECONDS: int = 45
    PEDESTRIAN_CLEARANCE_SECONDS: int = 4
    PEDESTRIAN_COOLDOWN_SECONDS: int = 45
    PEDESTRIAN_MAX_VEHICLE_COUNT: int = 5
    PEDESTRIAN_MIN_WAITING_COUNT: int = 1
    PEDESTRIAN_STALE_SECONDS: int = 30
    MIN_VEHICLE_GREEN_BEFORE_PED_SECONDS: int = 15

    # === Vehicle Counting & Congestion Thresholds ===
    CONGESTION_LOW_MAX_VEHICLES: int = 10
    CONGESTION_MEDIUM_MAX_VEHICLES: int = 25
    CONGESTION_HIGH_MAX_VEHICLES: int = 45
    STANDSTILL_SPEED_KMH: float = 3.0
    CONGESTION_STALE_SECONDS: int = 120

    # === Uploads & SSE & Overpass ===
    UPLOAD_DIR: str = "uploads"
    MAX_UPLOAD_BYTES: int = 5 * 1024 * 1024  # 5 MB
    SSE_HEARTBEAT_SECONDS: float = 15.0
    CAMERA_FRAME_STALE_SECONDS: float = 10.0
    OVERPASS_API_URL: str = "https://overpass.private.coffee/api/interpreter"
    OVERPASS_TIMEOUT_SECONDS: int = 20

    # === Kafka ===
    KAFKA_ENABLED: bool = True
    KAFKA_BOOTSTRAP: str = "localhost:9092"
    KAFKA_TOPIC_AMBULANCE_EVENTS: str = "ambulance.events"
    KAFKA_TOPIC_TRAFFIC_UPDATES: str = "traffic.updates"
    KAFKA_GROUP_ID: str = "ambulance-backend"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("SECRET_KEY", mode="before")
    @classmethod
    def ensure_secret_key(cls, v: str) -> str:
        env = os.getenv("ENVIRONMENT", "development").lower()
        if not v:
            if env == "production":
                raise ValueError("SECRET_KEY must be set in production environment")
            return secrets.token_urlsafe(32)
        return v

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
