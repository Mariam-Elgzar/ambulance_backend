from app.database import SessionLocal, engine, Base
from app import models

Base.metadata.create_all(bind=engine)

db = SessionLocal()

# إشارة 1: قريبة من الإحداثيات اللي بنبعت عليها (30.0444, 31.2357)
light1 = models.TrafficLight(
    name="إشارة الجمهورية",
    latitude=30.0444,
    longitude=31.2357,
    current_state="red",
    default_green_seconds=60,
    current_green_seconds=60,
)

# إشارة 2: متقاطعة معاها (قريبة جداً منها)
light2 = models.TrafficLight(
    name="إشارة التحرير",
    latitude=30.0445,
    longitude=31.2358,
    current_state="red",
    default_green_seconds=60,
    current_green_seconds=60,
)

db.add_all([light1, light2])
db.commit()

print(f"✅ Created {db.query(models.TrafficLight).count()} traffic lights")
db.close()