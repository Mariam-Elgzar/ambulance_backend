"""
AI Client for connecting the AI detection pipeline to the backend.
Configure BACKEND_URL and AI_API_KEY via environment variables.
"""
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

import requests

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000")
API_KEY = os.getenv("AI_API_KEY", "")


def _headers() -> dict[str, str]:
    if not API_KEY:
        raise RuntimeError("AI_API_KEY environment variable must be set")
    return {"X-API-Key": API_KEY}


def health():
    r = requests.get(f"{BACKEND_URL}/ai/health", headers=_headers(), timeout=5)
    r.raise_for_status()
    return r.json()


def send_heartbeat():
    r = requests.post(f"{BACKEND_URL}/ai/heartbeat", headers=_headers(), timeout=5)
    r.raise_for_status()
    return r.json()


def send_event(
    lat: float,
    lng: float,
    confidence: float,
    tracker_id: Optional[str] = None,
    speed_kmh: Optional[float] = None,
    heading: Optional[float] = None,
    priority: int = 1,
    camera_id: Optional[str] = None,
    location_name: Optional[str] = None,
    image_path: Optional[str] = None,
):
    """Send an AI ambulance detection event with explicit UTF-8 encoding."""
    timestamp = datetime.now(timezone.utc).isoformat()
    payload: dict = {
        "latitude": lat,
        "longitude": lng,
        "confidence": confidence,
        "priority": priority,
        "timestamp": timestamp,
    }
    if tracker_id:
        payload["tracker_id"] = tracker_id
    if speed_kmh is not None:
        payload["speed_kmh"] = speed_kmh
    if heading is not None:
        payload["heading"] = heading
    if camera_id:
        payload["camera_id"] = camera_id
    if location_name:
        payload["location_name"] = location_name

    if image_path:
        form_data = {k: str(v) for k, v in payload.items()}
        with open(image_path, "rb") as f:
            r = requests.post(
                f"{BACKEND_URL}/ai/events",
                headers=_headers(),
                data=form_data,
                files={"image": f},
                timeout=10,
            )
    else:
        r = requests.post(
            f"{BACKEND_URL}/ai/events",
            headers={**_headers(), "Content-Type": "application/json; charset=utf-8"},
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            timeout=10,
        )
    r.raise_for_status()
    return r.json()


def update_position(
    plate_number: str,
    lat: float,
    lng: float,
    speed_kmh: Optional[float] = None,
    heading: Optional[float] = None,
    priority: Optional[int] = None,
    camera_id: Optional[str] = None,
):
    payload: dict = {
        "latitude": lat,
        "longitude": lng,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if speed_kmh is not None:
        payload["speed_kmh"] = speed_kmh
    if heading is not None:
        payload["heading"] = heading
    if priority is not None:
        payload["priority"] = priority
    if camera_id:
        payload["camera_id"] = camera_id

    r = requests.post(
        f"{BACKEND_URL}/ai/ambulances/{plate_number}/location",
        headers=_headers(),
        json=payload,
        timeout=5,
    )
    r.raise_for_status()
    return r.json()


def report_congestion(
    road_id: int,
    level: Optional[str] = None,
    vehicle_count: Optional[int] = None,
    density: Optional[float] = None,
    average_speed_kmh: Optional[float] = None,
    is_standstill: Optional[bool] = None,
    confidence: Optional[float] = None,
    camera_id: Optional[str] = None,
):
    payload: dict = {"timestamp": datetime.now(timezone.utc).isoformat()}
    if level is not None:
        payload["congestion_level"] = level
    if vehicle_count is not None:
        payload["vehicle_count"] = vehicle_count
    if density is not None:
        payload["density"] = density
    if average_speed_kmh is not None:
        payload["average_speed_kmh"] = average_speed_kmh
    if is_standstill is not None:
        payload["is_standstill"] = is_standstill
    if confidence is not None:
        payload["confidence"] = confidence
    if camera_id is not None:
        payload["camera_id"] = camera_id

    r = requests.post(
        f"{BACKEND_URL}/ai/roads/{road_id}/congestion",
        headers=_headers(),
        json=payload,
        timeout=5,
    )
    r.raise_for_status()
    return r.json()


def report_pedestrians(
    pedestrians_present: bool,
    intersection_id: Optional[int] = None,
    crossing_id: Optional[int] = None,
    traffic_light_id: Optional[int] = None,
    waiting_count: Optional[int] = None,
    crossing_occupied: Optional[bool] = None,
    confidence: Optional[float] = None,
    camera_id: Optional[str] = None,
):
    payload: dict = {
        "pedestrians_present": pedestrians_present,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if intersection_id is not None:
        payload["intersection_id"] = intersection_id
    if crossing_id is not None:
        payload["crossing_id"] = crossing_id
    if traffic_light_id is not None:
        payload["traffic_light_id"] = traffic_light_id
    if waiting_count is not None:
        payload["waiting_count"] = waiting_count
    if crossing_occupied is not None:
        payload["crossing_occupied"] = crossing_occupied
    if confidence is not None:
        payload["confidence"] = confidence
    if camera_id is not None:
        payload["camera_id"] = camera_id

    r = requests.post(
        f"{BACKEND_URL}/ai/pedestrians",
        headers=_headers(),
        json=payload,
        timeout=5,
    )
    r.raise_for_status()
    return r.json()


if __name__ == "__main__":
    print("Health:", health())
    result = send_event(
        tracker_id=f"AMB-{uuid.uuid4().hex[:6].upper()}",
        lat=30.0444,
        lng=31.2357,
        confidence=0.92,
        camera_id="cam_01",
        location_name="شارع الجمهورية",
    )
    print("Event recorded:", result)
