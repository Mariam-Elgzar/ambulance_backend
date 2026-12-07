"""
AI Client — يربط مشروع الـ AI بالباك اند.
استبدلي الكود القديم بالكامل بالنسخة دي.
"""
import uuid
import requests
from datetime import datetime

BACKEND_URL = "http://127.0.0.1:8000"
API_KEY = "sk-ai-ambulance-2024-secret-key-change-me" 

HEADERS = {"X-API-Key": API_KEY}


# ============================================================
# 1. Health check
# ============================================================
def health():
    r = requests.get(f"{BACKEND_URL}/ai/health", headers=HEADERS, timeout=5)
    r.raise_for_status()
    return r.json()


# ============================================================
# 2. إرسال حدث كامل (مع صورة) — عند اكتشاف إسعاف جديد
# ============================================================
def send_event(plate_number, lat, lng, confidence,
               speed_kmh=None, heading=None,
               camera_id=None, location_name=None, image_path=None):
    data = {
        "plate_number": plate_number,
        "latitude": str(lat),
        "longitude": str(lng),
        "confidence": str(confidence),
    }
    if speed_kmh is not None: data["speed_kmh"] = str(speed_kmh)
    if heading is not None:   data["heading"] = str(heading)
    if camera_id:             data["camera_id"] = camera_id
    if location_name:         data["location_name"] = location_name

    files = None
    if image_path:
        f = open(image_path, "rb")
        files = {"image": f}

    try:
        r = requests.post(
            f"{BACKEND_URL}/ai/events",
            headers=HEADERS, data=data, files=files, timeout=10
        )
        r.raise_for_status()
        return r.json()
    finally:
        if files:
            files["image"].close()


# ============================================================
# 3. تحديث موقع إسعاف (خفيف — للتردد العالي)
# ============================================================
def update_position(plate_number, lat, lng, speed_kmh=None, heading=None):
    payload = {
        "latitude": lat,
        "longitude": lng,
        "timestamp": datetime.utcnow().isoformat() + "Z",
    }
    if speed_kmh is not None: payload["speed_kmh"] = speed_kmh
    if heading is not None:   payload["heading"] = heading

    r = requests.post(
        f"{BACKEND_URL}/ai/ambulances/{plate_number}/location",
        headers=HEADERS, json=payload, timeout=5
    )
    r.raise_for_status()
    return r.json()


# ============================================================
# 4. الإبلاغ عن زحمة طريق
# ============================================================
def report_congestion(road_id, level, confidence=None, source=None):
    payload = {"congestion_level": level}
    if confidence is not None: payload["confidence"] = confidence
    if source:                 payload["source"] = source

    r = requests.post(
        f"{BACKEND_URL}/ai/roads/{road_id}/congestion",
        headers=HEADERS, json=payload, timeout=5
    )
    r.raise_for_status()
    return r.json()


# ============================================================
# مثال للاستخدام
# ============================================================
if __name__ == "__main__":
    print("Health:", health())

    # محاكاة اكتشاف إسعاف
    result = send_event(
        plate_number=f"UNKNOWN-{uuid.uuid4().hex[:6]}",
        lat=30.0444, lng=31.2357,
        confidence=0.92, speed_kmh=65, heading=90,
        camera_id="cam_01",
        location_name="شارع الجمهورية",
        image_path="app/design4.PNG",
    )
    print("Event recorded:", result)

    # تحديث موقع فقط (بدون صورة)
    pos = update_position("AMB-001", 30.0445, 31.2358, speed_kmh=70, heading=180)
    print("Position updated:", pos)