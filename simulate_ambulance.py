"""
simulate_ambulance.py
=====================
Development Ambulance Route Simulator for EgyTraffic AI.
Simulates sequential GPS movement along a route (approach -> entry -> exit -> complete),
marks all events with `is_simulated=True`, and sends periodic `/ai/heartbeat` pings
so AI health monitoring stays accurate during development testing.

NOTE: For development/testing only. Real deployments use actual AI camera/GPS feeds.
"""
import math
import os
import random
import threading
import time
from datetime import datetime, timezone

import requests

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("AI_API_KEY", "sk-ai-ambulance-2024-secret-key-change-me")
HEADERS = {
    "Content-Type": "application/json",
    "X-API-Key": API_KEY,
}

# Seeded Cairo intersections/lights (El-Gomhoreya, El-Tahrir, El-Abbassia)
LIGHTS = [
    ("Al-Jumhuriya Signal 1", 30.0441168, 31.2361369, 0.0),
    ("Al-Jumhuriya Signal 2", 30.0436265, 31.2362720, 90.0),
    ("Al-Jumhuriya Signal 3", 30.0442857, 31.2352014, 180.0),
    ("Al-Jumhuriya Signal 4", 30.0449141, 31.2352976, 270.0),
    ("Al-Tahrir Signal 1", 30.0462049, 31.2351825, 0.0),
    ("Al-Tahrir Signal 2", 30.0460007, 31.2350790, 90.0),
    ("Al-Abbassia Signal 1", 30.0494966, 31.2466632, 0.0),
    ("Al-Abbassia Signal 2", 30.0493770, 31.2465447, 90.0),
]


OSRM_URLS = [
    "https://router.project-osrm.org",
    "https://routing.openstreetmap.de/routed-car",
]


def _offset_lat_lng(lat: float, lng: float, bearing_deg: float, meters: float) -> tuple[float, float]:
    """Offset (lat, lng) by `meters` along `bearing_deg` (0=N, 90=E, 180=S, 270=W)."""
    rad = math.radians(bearing_deg)
    dlat = (meters * math.cos(rad)) / 111320.0
    dlng = (meters * math.sin(rad)) / (111320.0 * math.cos(math.radians(lat)))
    return round(lat + dlat, 7), round(lng + dlng, 7)


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlng / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _bearing(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlng = math.radians(lng2 - lng1)
    y = math.sin(dlng) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlng)
    return round((math.degrees(math.atan2(y, x)) + 360.0) % 360.0, 1)


def _interpolate_route(
    start_lat: float, start_lng: float, end_lat: float, end_lng: float, steps: int = 12
) -> list[list[float]]:
    pts = []
    for i in range(steps + 1):
        t = i / steps
        pts.append(
            [
                round(start_lat + (end_lat - start_lat) * t, 7),
                round(start_lng + (end_lng - start_lng) * t, 7),
            ]
        )
    return pts


def _resample_polyline(points: list[list[float]], step_meters: float = 30.0) -> list[list[float]]:
    """Resample a [lat, lng] polyline into evenly spaced points (~30m apart) for smooth driving."""
    if len(points) < 2:
        return points
    out = [points[0]]
    for i in range(1, len(points)):
        p0 = out[-1]
        p1 = points[i]
        dist = _haversine_m(p0[0], p0[1], p1[0], p1[1])
        if dist < 5.0 and i < len(points) - 1:
            continue
        if dist > step_meters:
            n = max(1, int(dist // step_meters))
            for k in range(1, n):
                t = k / n
                out.append(
                    [
                        round(p0[0] + (p1[0] - p0[0]) * t, 7),
                        round(p0[1] + (p1[1] - p0[1]) * t, 7),
                    ]
                )
        out.append([round(p1[0], 7), round(p1[1], 7)])
    return out


def fetch_street_route(
    via_points: list[tuple[float, float]],
) -> list[list[float]]:
    """
    Fetch real driving route along OpenStreetMap streets via OSRM.
    Returns list of [lat, lng] pairs (Leaflet order). Falls back to straight interpolation if offline.
    """
    coords_str = ";".join(f"{lng:.6f},{lat:.6f}" for lat, lng in via_points)
    for base in OSRM_URLS:
        url = f"{base}/route/v1/driving/{coords_str}?overview=full&geometries=geojson&continue_straight=true"
        try:
            r = requests.get(url, timeout=6)
            if r.status_code == 200:
                data = r.json()
                routes = data.get("routes") or []
                if data.get("code") == "Ok" and routes:
                    # OSRM GeoJSON returns [lng, lat] -> convert to [lat, lng]
                    raw_pts = [
                        [round(float(lat), 7), round(float(lng), 7)]
                        for lng, lat in routes[0]["geometry"]["coordinates"]
                    ]
                    if len(raw_pts) >= 2:
                        return _resample_polyline(raw_pts, step_meters=30.0)
        except Exception:
            continue

    # Offline fallback
    merged: list[list[float]] = []
    for i in range(len(via_points) - 1):
        seg = _interpolate_route(
            via_points[i][0], via_points[i][1], via_points[i + 1][0], via_points[i + 1][1], steps=7
        )
        if merged:
            seg = seg[1:]
        merged.extend(seg)
    return merged


def send_heartbeat_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            requests.post(f"{BACKEND_URL}/ai/heartbeat", headers=HEADERS, timeout=4)
        except Exception:
            pass
        stop_event.wait(15)


def send_initial_detection(
    tracker_id: str,
    lat: float,
    lng: float,
    heading: float,
    speed_kmh: float,
    route_waypoints: list[list[float]],
    priority: int = 1,
    location_name: str | None = None,
) -> dict | None:
    payload = {
        "tracker_id": tracker_id,
        "latitude": lat,
        "longitude": lng,
        "confidence": 0.96,
        "speed_kmh": speed_kmh,
        "heading": heading,
        "priority": priority,
        "location_name": location_name,
        "is_simulated": True,
        "route_waypoints": route_waypoints,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    try:
        r = requests.post(f"{BACKEND_URL}/ai/events", json=payload, headers=HEADERS, timeout=6)
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        print(f"  [ERROR] POST /ai/events failed: {exc}")
        return None


def send_location_update(
    tracker_id: str,
    lat: float,
    lng: float,
    heading: float,
    speed_kmh: float,
    route_waypoints: list[list[float]],
    priority: int = 1,
) -> dict | None:
    payload = {
        "latitude": lat,
        "longitude": lng,
        "speed_kmh": speed_kmh,
        "heading": heading,
        "priority": priority,
        "is_simulated": True,
        "route_waypoints": route_waypoints,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    try:
        r = requests.post(
            f"{BACKEND_URL}/ai/ambulances/{tracker_id}/location",
            json=payload,
            headers=HEADERS,
            timeout=6,
        )
        r.raise_for_status()
        return r.json()
    except Exception as exc:
        print(f"  [ERROR] POST /ai/ambulances/{tracker_id}/location failed: {exc}")
        return None


def complete_trip(tracker_id: str) -> None:
    try:
        requests.post(
            f"{BACKEND_URL}/ai/ambulances/{tracker_id}/complete",
            headers=HEADERS,
            timeout=6,
        )
    except Exception as exc:
        print(f"  [WARN] Failed completing trip for {tracker_id}: {exc}")


def run_route_simulation(
    tracker_id: str,
    start_lat: float,
    start_lng: float,
    end_lat: float,
    end_lng: float,
    label: str = "Custom route",
    speed_kmh: float = 55.0,
    step_delay: float = 0.7,
    priority: int = 1,
    via_lat: float | None = None,
    via_lng: float | None = None,
) -> None:
    via_points = [(start_lat, start_lng)]
    if via_lat is not None and via_lng is not None:
        via_points.append((via_lat, via_lng))
    via_points.append((end_lat, end_lng))

    waypoints = fetch_street_route(via_points)
    heading = _bearing(waypoints[0][0], waypoints[0][1], waypoints[1][0], waypoints[1][1])
    print(f"\n[SIM] Dispatching {tracker_id} -> {label} ({len(waypoints)} street waypoints)")

    first_lat, first_lng = waypoints[0]
    res = send_initial_detection(
        tracker_id,
        first_lat,
        first_lng,
        heading,
        speed_kmh,
        waypoints,
        priority=priority,
        location_name=label,
    )
    if not res:
        return
    act = res.get("traffic_action") or {}
    print(
        f"  Step 1/{len(waypoints)}: ({first_lat}, {first_lng}) hdg={heading} -> "
        f"light={act.get('opened_light') or 'none'} mode={act.get('mode') or '-'} op={act.get('operation_id') or '-'}"
    )

    prev_lat, prev_lng = first_lat, first_lng
    for idx, (lat, lng) in enumerate(waypoints[1:], start=2):
        time.sleep(step_delay)
        if _haversine_m(prev_lat, prev_lng, lat, lng) >= 2.0:
            heading = _bearing(prev_lat, prev_lng, lat, lng)
        upd = send_location_update(tracker_id, lat, lng, heading, speed_kmh, waypoints, priority=priority)
        if upd:
            act = upd.get("traffic_action") or {}
            print(
                f"  Step {idx}/{len(waypoints)}: ({lat}, {lng}) hdg={heading} -> "
                f"light={act.get('opened_light') or upd.get('nearest_light') or '-'} "
                f"state={upd.get('light_state') or '-'} mode={act.get('mode') or '-'}"
            )
        prev_lat, prev_lng = lat, lng

    time.sleep(1.0)
    complete_trip(tracker_id)
    print(f"[SIM] {tracker_id} completed route and returned to available.")


def simulate_through_light(light_idx: int, tracker_id: str | None = None, priority: int = 1) -> None:
    name, lat, lng, heading = LIGHTS[light_idx]
    tid = tracker_id or f"SIM-AMB-{random.randint(100, 999)}"
    # Start 240m upstream and end 220m downstream, snapped to real OSM street via the signal
    start_lat, start_lng = _offset_lat_lng(lat, lng, (heading + 180.0) % 360.0, 240.0)
    end_lat, end_lng = _offset_lat_lng(lat, lng, heading, 220.0)
    run_route_simulation(
        tid,
        start_lat,
        start_lng,
        end_lat,
        end_lng,
        label=name,
        priority=priority,
        via_lat=lat,
        via_lng=lng,
    )


def main() -> None:
    stop_event = threading.Event()
    hb_thread = threading.Thread(target=send_heartbeat_loop, args=(stop_event,), daemon=True)
    hb_thread.start()

    print("=" * 60)
    print("EgyTraffic AI - Development Ambulance Route Simulator")
    print(f"Backend: {BACKEND_URL}")
    print("=" * 60)
    print("1. Dispatch ambulance through a specific signal (full approach -> pass)")
    print("2. Dispatch ambulance at El-Gomhoreya & El-Abbassia concurrently")
    print("3. Dispatch 2 ambulances approaching the SAME intersection (El-Gomhoreya)")
    print("4. Dispatch custom start -> destination coordinates")
    print("5. Auto-simulate continuous dispatches (Ctrl+C to stop)")
    print("q. Quit")

    try:
        while True:
            choice = input("\nChoose [1/2/3/4/5/q]: ").strip().lower()
            if choice == "q":
                break
            elif choice == "1":
                for i, (name, _, _, _) in enumerate(LIGHTS, 1):
                    print(f"  {i}. {name}")
                try:
                    idx = int(input(f"Select signal (1-{len(LIGHTS)}): ").strip()) - 1
                    if 0 <= idx < len(LIGHTS):
                        simulate_through_light(idx)
                    else:
                        print("Invalid selection.")
                except ValueError:
                    print("Invalid number.")
            elif choice == "2":
                t1 = threading.Thread(target=simulate_through_light, args=(0, f"SIM-GOM-{random.randint(10,99)}"))
                t2 = threading.Thread(target=simulate_through_light, args=(6, f"SIM-ABB-{random.randint(10,99)}"))
                t1.start()
                t2.start()
                t1.join()
                t2.join()
            elif choice == "3":
                t1 = threading.Thread(target=simulate_through_light, args=(0, f"SIM-A-{random.randint(10,99)}", 1))
                t2 = threading.Thread(target=simulate_through_light, args=(1, f"SIM-B-{random.randint(10,99)}", 2))
                t1.start()
                time.sleep(1.0)
                t2.start()
                t1.join()
                t2.join()
            elif choice == "4":
                try:
                    slat = float(input("Start latitude  (e.g. 30.0420): ").strip())
                    slng = float(input("Start longitude (e.g. 31.2361): ").strip())
                    elat = float(input("End latitude    (e.g. 30.0462): ").strip())
                    elng = float(input("End longitude   (e.g. 31.2361): ").strip())
                    tid = input("Tracker ID (blank for auto): ").strip().upper() or f"SIM-AMB-{random.randint(100,999)}"
                    run_route_simulation(tid, slat, slng, elat, elng, label="Custom Route")
                except ValueError:
                    print("Invalid coordinates.")
            elif choice == "5":
                print("Auto-simulator running (Ctrl+C to stop current loop)...")
                try:
                    while True:
                        idx = random.randrange(len(LIGHTS))
                        simulate_through_light(idx)
                        time.sleep(3)
                except KeyboardInterrupt:
                    print("\nAuto-simulator stopped.")
            else:
                print("Invalid choice.")
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
