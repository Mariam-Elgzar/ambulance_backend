import requests
from datetime import datetime

BACKEND_URL = "http://127.0.0.1:8000"

# 1. اعمل لوجين (مرة واحدة، وخزني التوكن)
def login(email, password):
    res = requests.post(
        f"{BACKEND_URL}/auth/login",
        data={"username": email, "password": password}
    )
    res.raise_for_status()
    return res.json()["access_token"]


# 2. ابعت الحدث لما يكتشف إسعاف
def send_ambulance_event(token, image_path, location_name=None,
                         lat=None, lng=None, confidence=None):
    headers = {"Authorization": f"Bearer {token}"}
    files = {}
    data = {}

    if image_path:
        files["image"] = open(image_path, "rb")
    if location_name:
        data["location_name"] = location_name
    if lat is not None:
        data["latitude"] = str(lat)
    if lng is not None:
        data["longitude"] = str(lng)
    if confidence is not None:
        data["confidence"] = str(confidence)

    res = requests.post(f"{BACKEND_URL}/events/", headers=headers, data=data, files=files)
    res.raise_for_status()
    return res.json()


# مثال: استخدمي ده جوه حلقة الـ YOLO
if __name__ == "__main__":
    token = login("admin@test.com", "abc123")
    # افترضي إن الـ AI حفظ صورة الإسعاف في detected.jpg
    result = send_ambulance_event(
        token=token,
        image_path="app/design4.PNG",
        location_name="شارع الجمهورية - إشارة 1",
        lat=30.0444,
        lng=31.2357,
        confidence=0.92
    )
    print("recorded :", result)