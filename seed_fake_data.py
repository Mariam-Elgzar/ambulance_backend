"""
سكربت لزرع بيانات وهمية (fake data) عشان نختبر الريبورت.
بيشتغل من جذر المشروع: python seed_fake_data.py
"""
import os
import random
from datetime import datetime, timedelta
from app.database import SessionLocal, engine, Base
from app import models

# تأكدي إن الجداول موجودة
Base.metadata.create_all(bind=engine)

UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

# ---------- بيانات وهمية ----------
PLACES = [
    ("Al-Jumhuriya Signal 1", 30.0444, 31.2357),
    ("Al-Tahrir Signal 1", 30.0442, 31.2354),
    ("Nile Corniche Signal", 30.0380, 31.2300),
    ("Al-Haram Signal", 29.9765, 31.1700),
    ("Nasr City Signal", 30.0510, 31.3650),
    ("Heliopolis Signal", 30.0870, 31.3300),
]

def make_fake_image(path: str, text: str):
    """
    بنعمل صورة PNG بسيطة فيها نص، بدل ما نستخدم صورة حقيقية.
    pillow بييجي مع reportlab، فمفيش تنصيب إضافي.
    """
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (400, 200), color=(30, 80, 160))
    draw = ImageDraw.Draw(img)
    draw.text((20, 80), f"FAKE: {text}", fill=(255, 255, 255))
    draw.text((20, 120), "Ambulance detected", fill=(255, 220, 0))
    img.save(path)


def seed(num_events: int = 15):
    db = SessionLocal()

    # 1) تأكدي إن فيه مستخدم (عشان الـ event يتربط بيه)
    user = db.query(models.User).filter(models.User.email == "admin@test.com").first()
    if not user:
        print("⚠️  مفيش مستخدم admin@test.com — اعمل signup الأول من /docs")
        db.close()
        return

    print(f"feeding {num_events} virtual event...")

    now = datetime.utcnow()

    for i in range(num_events):
        place_name, lat, lng = random.choice(PLACES)

        # وقت عشوائي في آخر 7 أيام
        ts = now - timedelta(
            days=random.randint(0, 6),
            hours=random.randint(0, 23),
            minutes=random.randint(0, 59),
        )

        # صورة وهمية
        img_filename = f"fake_{i+1}_{ts.strftime('%Y%m%d%H%M%S')}.png"
        img_path = os.path.join(UPLOAD_DIR, img_filename)
        make_fake_image(img_path, place_name)

        event = models.AmbulanceEvent(
            timestamp=ts,
            location_name=place_name,
            latitude=lat,
            longitude=lng,
            image_path=img_path.replace("\\", "/"),
            confidence=round(random.uniform(0.70, 0.99), 2),
            user_id=user.id,
        )
        db.add(event)
        print(f"  ✓ [{i+1:02d}] {ts.strftime('%Y-%m-%d %H:%M')} | {place_name} | conf={event.confidence}")

    db.commit()
    db.close()
    print(f"\n✅ feeding done {num_events} event successfully")
    print("open http://127.0.0.1:8000/docs try /reports/download/pdf")


if __name__ == "__main__":
    seed(num_events=15)