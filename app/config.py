from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    SECRET_KEY: str = "change-this-in-production-super-secret-key"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24

    # === SMTP / Email ===
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = "alaamarym7@gmail.com"              # إيميلك اللي هيبعت (e.g. you@gmail.com)
    SMTP_PASSWORD: str = "nilyqwrgafdezofo"          # الـ App Password (16 حرف بدون مسافات)
    ADMIN_EMAIL: str = "mariamelgzar7234113@gmail.com"            # الإيميل اللي هيستقبل الريبورت

    # === AI API Key ===
    AI_API_KEY: str = "sk-ai-ambulance-2024-secret-key-change-me"

    # === Kafka ===
    KAFKA_BOOTSTRAP: str = "localhost:9092"
    KAFKA_TOPIC_AMBULANCE_EVENTS: str = "ambulance.events"
    KAFKA_TOPIC_TRAFFIC_UPDATES: str = "traffic.updates"
    KAFKA_GROUP_ID: str = "ambulance-backend"

    class Config:
        env_file = ".env"

settings = Settings()