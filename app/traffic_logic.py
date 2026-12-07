import random
from datetime import datetime
from math import cos, sin, radians, sqrt

from sqlalchemy.orm import Session
from . import models


# ============================================================
# 1. Helpers
# ============================================================
def haversine_meters(lat1, lon1, lat2, lon2):
    """المسافة بين نقطتين بالمتر."""
    R = 6371000
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlambda = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2) ** 2
    return 2 * R * sqrt(a)


def find_nearest_traffic_light(lat, lng, db: Session, max_distance_meters=500):
    lights = db.query(models.TrafficLight).all()
    if not lights:
        return None

    nearest = None
    min_dist = max_distance_meters
    for light in lights:
        d = haversine_meters(lat, lng, light.latitude, light.longitude)
        if d < min_dist:
            min_dist = d
            nearest = light
    return nearest


def find_crossing_lights(light, db: Session):
    all_lights = db.query(models.TrafficLight).filter(
        models.TrafficLight.id != light.id
    ).all()
    return [
        l for l in all_lights
        if haversine_meters(light.latitude, light.longitude, l.latitude, l.longitude) < 50
    ]


def get_green_time_by_hour(light=None):
    hour = datetime.utcnow().hour
    if 0 <= hour < 6:
        return 40
    elif 6 <= hour < 10:
        return 60
    elif 10 <= hour < 16:
        return 70
    elif 16 <= hour < 20:
        return 90
    else:
        return 60


# ============================================================
# 2. حساب الوقت الذكي (Smart Green Time)
# ============================================================
def calculate_smart_green_time(distance_meters, speed_kmh, congestion_level):
    speed_ms = max(speed_kmh or 10, 10) / 3.6
    travel_time = distance_meters / speed_ms

    buffer = 30
    if congestion_level == "high":
        travel_time *= 1.5
    elif congestion_level == "medium":
        travel_time *= 1.2

    total_time = int(travel_time + buffer)
    return max(45, min(total_time, 180))


# ============================================================
# 3. منطق الإشارات
# ============================================================
def handle_ambulance_approaching(ambulance_lat, ambulance_lng, speed_kmh, congestion, db: Session):
    nearest = find_nearest_traffic_light(ambulance_lat, ambulance_lng, db, max_distance_meters=500)
    if not nearest:
        return None

    distance = haversine_meters(ambulance_lat, ambulance_lng, nearest.latitude, nearest.longitude)
    smart_time = calculate_smart_green_time(distance, speed_kmh, congestion or nearest.congestion_level)

    # فتح الإشارة
    nearest.current_state = "green"
    nearest.is_emergency_override = True
    nearest.current_green_seconds = smart_time
    nearest.updated_at = datetime.utcnow()

    # قفل المتقاطعات
    crossing = find_crossing_lights(nearest, db)
    for cl in crossing:
        cl.current_state = "red"
        cl.current_green_seconds = smart_time
        cl.updated_at = datetime.utcnow()

    db.commit()
    return {
        "opened_light": nearest.name,
        "closed_lights": [c.name for c in crossing],
        "green_seconds": smart_time,
        "distance_meters": round(distance),
        "mode": "emergency"
    }


def adjust_timing_for_congestion(light, db: Session):
    if light.is_emergency_override:
        light.current_state = "green"
        base = 90
        if light.congestion_level == "high":
            base = 120
        elif light.congestion_level == "medium":
            base = 105
        light.current_green_seconds = max(base, light.current_green_seconds)
        light.updated_at = datetime.utcnow()

        for cl in find_crossing_lights(light, db):
            cl.current_state = "red"
            cl.is_emergency_override = False
            cl.current_green_seconds = light.current_green_seconds
            cl.updated_at = datetime.utcnow()
    else:
        if light.congestion_level == "high":
            light.current_green_seconds = 120
        elif light.congestion_level == "medium":
            light.current_green_seconds = 90
        else:
            light.current_green_seconds = get_green_time_by_hour(light)
        light.updated_at = datetime.utcnow()

        for cl in find_crossing_lights(light, db):
            if not cl.is_emergency_override:
                cl.current_green_seconds = max(20, light.current_green_seconds // 3)
                cl.updated_at = datetime.utcnow()

    db.commit()
    return {
        "mode": "emergency" if light.is_emergency_override else "normal",
        "green_seconds": light.current_green_seconds,
        "state": light.current_state,
    }


def reset_light_to_default(light, db: Session):
    light.is_emergency_override = False
    light.current_state = "red"
    light.updated_at = datetime.utcnow()
    adjust_timing_for_congestion(light, db)


def tick_traffic_lights(db: Session):
    from .kafka_client import publish_traffic_update  # استيراد هنا عشان نتجنب circular import
    import asyncio

    lights = db.query(models.TrafficLight).all()
    now = datetime.utcnow()
    changed = []

    for light in lights:
        if light.is_emergency_override:
            continue

        elapsed = (now - light.updated_at).total_seconds()
        old_state = light.current_state

        if light.current_state == "green" and elapsed >= light.current_green_seconds:
            light.current_state = "yellow"
            light.updated_at = now
        elif light.current_state == "yellow" and elapsed >= 5:
            light.current_state = "red"
            light.updated_at = now
        elif light.current_state == "red" and elapsed >= 30:
            light.current_state = "green"
            light.current_green_seconds = get_green_time_by_hour()
            light.updated_at = now

        if old_state != light.current_state:
            changed.append({
                "id": light.id,
                "name": light.name,
                "state": light.current_state,
                "green_seconds": light.current_green_seconds,
            })

    db.commit()

    # ابعت التغييرات للفرونت
    if changed:
        for c in changed:
            try:
                # نشر الحدث في Kafka (اللي بيروح للـ SSE)
                asyncio.create_task(publish_traffic_update({
                    "type": "light_state_changed",
                    **c
                }))
            except Exception as e:
                print(f"⚠️ Failed to publish light change: {e}")


# ============================================================
# 4. منطق الإسعافات
# ============================================================
def register_ambulance(plate, lat, lng, road_id=None, is_simulated=False, db=None):
    amb = db.query(models.Ambulance).filter(
        models.Ambulance.plate_number == plate
    ).first()

    if amb:
        amb.latitude = lat
        amb.longitude = lng
        amb.road_id = road_id
        amb.last_seen = datetime.utcnow()
    else:
        amb = models.Ambulance(
            plate_number=plate, latitude=lat, longitude=lng,
            road_id=road_id, is_simulated=is_simulated, status="en_route"
        )
        db.add(amb)

    db.commit()
    db.refresh(amb)
    return amb


def on_ambulance_moved(ambulance, db: Session):
    if ambulance.status != "en_route":
        return None

    nearest = find_nearest_traffic_light(
        ambulance.latitude, ambulance.longitude, db, max_distance_meters=300
    )

    # ✨ التعديل: نفتح الإشارة لو الإسعاف قريب، بغض النظر عن حالتها
    if nearest and not nearest.is_emergency_override:
        return handle_ambulance_approaching(
            ambulance.latitude,
            ambulance.longitude,
            speed_kmh=ambulance.speed_kmh or 60,
            congestion=nearest.congestion_level or "low",
            db=db
        )

    # الإسعاف بعد عن الإشارات اللي فيها override
    stale_lights = db.query(models.TrafficLight).filter(
        models.TrafficLight.is_emergency_override == True
    ).all()
    for light in stale_lights:
        d = haversine_meters(
            ambulance.latitude, ambulance.longitude,
            light.latitude, light.longitude
        )
        if d > 300:
            reset_light_to_default(light, db)

    return None

def simulate_ambulance_movement(db: Session):
    ambs = db.query(models.Ambulance).filter(
        models.Ambulance.is_simulated == True,
        models.Ambulance.status == "en_route"
    ).all()

    for amb in ambs:
        step = 0.0005
        amb.latitude += random.uniform(-step, step)
        amb.longitude += random.uniform(-step, step)
        amb.speed_kmh = random.uniform(30, 80)
        amb.heading = random.uniform(0, 360)
        amb.last_seen = datetime.utcnow()

        on_ambulance_moved(amb, db)

    db.commit()


# ============================================================
# 5. منطق الطرق
# ============================================================
def update_road_congestion(road_id, congestion_level, db: Session):
    road = db.query(models.Road).filter(models.Road.id == road_id).first()
    if not road:
        return None

    road.congestion_level = congestion_level
    road.updated_at = datetime.utcnow()

    if road.traffic_light_id:
        light = db.query(models.TrafficLight).filter(
            models.TrafficLight.id == road.traffic_light_id
        ).first()
        if light:
            light.congestion_level = congestion_level
            adjust_timing_for_congestion(light, db)

    db.commit()
    return {
        "road_id": road.id,
        "congestion_level": road.congestion_level,
        "color": {"low": "green", "medium": "orange", "high": "red"}[congestion_level],
    }