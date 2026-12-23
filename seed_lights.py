"""
seed_real_lights.py
===================
يمسح كل الإشارات والتقاطعات القديمة، ويزرع 8 إشارات حقيقية
موزعة على 3 تقاطعات حسب القرب الجغرافي.
"""
from datetime import datetime
from app.database import session_scope
from app import models
from app.migrations import run_migrations


def seed_real_lights():
    run_migrations()

    with session_scope() as db:
        # ============================================================
        # 1. مسح القديم (بالترتيب الصح عشان الـ FK)
        # ============================================================
        print("🗑️  Deleting old data...")
        db.query(models.IntersectionLight).delete()
        db.query(models.SignalConflict).delete()
        db.query(models.TrafficLight).delete()
        db.query(models.Intersection).delete()
        db.flush()

        # ============================================================
        # 2. إنشاء التقاطعات (3 تقاطعات)
        # ============================================================
        print("🏗️  Creating intersections...")

        # تقاطع 1: أول 4 إشارات
        inter1 = models.Intersection(
            name="Al-Jumhuriya Intersection",
            latitude=30.0442,
            longitude=31.2358,
            phase_state="normal",
            is_emergency_mode=False,
            updated_at=datetime.utcnow(),
        )
        # تقاطع 2: الإشارتين اللي بعدهم
        inter2 = models.Intersection(
            name="Al-Tahrir Intersection",
            latitude=30.0461,
            longitude=31.2351,
            phase_state="normal",
            is_emergency_mode=False,
            updated_at=datetime.utcnow(),
        )
        # تقاطع 3: آخر إشارتين
        inter3 = models.Intersection(
            name="Al-Abbassia Intersection",
            latitude=30.0494,
            longitude=31.2466,
            phase_state="normal",
            is_emergency_mode=False,
            updated_at=datetime.utcnow(),
        )
        db.add_all([inter1, inter2, inter3])
        db.flush()

        # ============================================================
        # 3. إنشاء 8 إشارات حقيقية
        # ============================================================
        print("🚦 Creating 8 real traffic lights...")
        now = datetime.utcnow()

        lights_data = [
            # --- Al-Jumhuriya Intersection (4 signals) ---
            ("Al-Jumhuriya Signal 1", 30.0441168, 31.2361369, 0.0, inter1, 0, 0),
            ("Al-Jumhuriya Signal 2", 30.0436265, 31.236272,  90.0, inter1, 1, 1),
            ("Al-Jumhuriya Signal 3", 30.0442857, 31.2352014, 180.0, inter1, 2, 2),
            ("Al-Jumhuriya Signal 4", 30.0449141, 31.2352976, 270.0, inter1, 3, 3),
            # --- Al-Tahrir Intersection (2 signals) ---
            ("Al-Tahrir Signal 1", 30.0462049, 31.2351825, 0.0, inter2, 0, 0),
            ("Al-Tahrir Signal 2", 30.0460007, 31.235079,  90.0, inter2, 1, 1),
            # --- Al-Abbassia Intersection (2 signals) ---
            ("Al-Abbassia Signal 1", 30.0494966, 31.2466632, 0.0, inter3, 0, 0),
            ("Al-Abbassia Signal 2", 30.049377,  31.2465447, 90.0, inter3, 1, 1),
        ]

        created_lights = []
        for name, lat, lng, heading, inter, order, group in lights_data:
            light = models.TrafficLight(
                name=name,
                latitude=lat,
                longitude=lng,
                approach_heading=heading,
                current_state="red",
                default_green_seconds=60,
                current_green_seconds=60,
                updated_at=now,
                state_entered_at=now,
                congestion_level="low",
                pedestrian_override=False,
            )
            db.add(light)
            db.flush()
            created_lights.append(light)

            # ربط الإشارة بالتقاطع
            db.add(
                models.IntersectionLight(
                    intersection_id=inter.id,
                    traffic_light_id=light.id,
                    phase_order=order,
                    phase_group=group,
                )
            )

        # ============================================================
        # 4. تعيين الإشارة النشطة لكل تقاطع (أول إشارة)
        # ============================================================
        # نجيب أول إشارة في كل تقاطع
        for inter in [inter1, inter2, inter3]:
            link = (
                db.query(models.IntersectionLight)
                .filter(models.IntersectionLight.intersection_id == inter.id)
                .order_by(models.IntersectionLight.phase_order)
                .first()
            )
            if link:
                inter.active_light_id = link.traffic_light_id

        db.commit()

        # ============================================================
        # 5. طباعة الملخص
        # ============================================================
        print(f"\n✅ Created:")
        print(f"   - {db.query(models.Intersection).count()} intersections")
        print(f"   - {db.query(models.TrafficLight).count()} traffic lights")
        print(f"   - {db.query(models.IntersectionLight).count()} links")
        print("\n📍 Intersections:")
        for inter in db.query(models.Intersection).all():
            print(f"   [{inter.id}] {inter.name} ({inter.latitude}, {inter.longitude})")
            for link in db.query(models.IntersectionLight).filter(
                models.IntersectionLight.intersection_id == inter.id
            ).all():
                light = db.query(models.TrafficLight).filter(
                    models.TrafficLight.id == link.traffic_light_id
                ).first()
                if light:
                    print(f"      - {light.name} ({light.latitude}, {light.longitude})")


if __name__ == "__main__":
    seed_real_lights()