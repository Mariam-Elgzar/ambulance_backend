import asyncio
import io
import json
from datetime import timedelta

from app import kafka_client, models
from app.realtime import ai_monitor, realtime_hub
from app.services.notification_service import log_system_event


def _make_png_bytes() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def _seed_intersection(db):
    inter = models.Intersection(name="Test Square", latitude=30.04445, longitude=31.23575)
    db.add(inter)
    db.flush()
    l1 = models.TrafficLight(
        name="Light A",
        latitude=30.0444,
        longitude=31.2357,
        approach_heading=0.0,
        current_state="red",
    )
    l2 = models.TrafficLight(
        name="Light B",
        latitude=30.0445,
        longitude=31.2358,
        approach_heading=90.0,
        current_state="red",
    )
    db.add_all([l1, l2])
    db.flush()
    road = models.Road(
        name="Republic St",
        traffic_light_id=l1.id,
        intersection_id=inter.id,
        start_latitude=30.0400,
        start_longitude=31.2357,
        end_latitude=30.0444,
        end_longitude=31.2357,
    )
    db.add(road)
    db.add_all([
        models.IntersectionLight(
            intersection_id=inter.id, traffic_light_id=l1.id, phase_order=0, phase_group=0
        ),
        models.IntersectionLight(
            intersection_id=inter.id, traffic_light_id=l2.id, phase_order=1, phase_group=1
        ),
    ])
    db.commit()
    return inter, l1, l2, road


def test_ai_invalid_api_key_rejected(client):
    r = client.post(
        "/ai/events",
        headers={"X-API-Key": "wrong-key"},
        json={"plate_number": "AMB-1", "latitude": 30.0, "longitude": 31.0, "confidence": 0.9},
    )
    assert r.status_code == 401


def test_ai_missing_telemetry_stays_null_not_zero_and_garbled_arabic_flagged(client, db, ai_headers):
    inter, l1, _, road = _seed_intersection(db)
    # Register a camera with valid Arabic location
    r_cam = client.post(
        "/ai/cameras",
        headers=ai_headers,
        json={
            "camera_id": "cam_01",
            "name": "Republic Cam",
            "location_name": "إشارة الجمهورية",
            "road_id": road.id,
            "intersection_id": inter.id,
            "traffic_light_id": l1.id,
        },
    )
    assert r_cam.status_code == 201

    # Send event WITHOUT speed_kmh/heading and with garbled Windows question marks
    r = client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "plate_number": "AMB-NO-FAKE",
            "latitude": 30.0434,
            "longitude": 31.2357,
            "confidence": 0.95,
            "camera_id": "cam_01",
            "location_name": "????? ????????",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["telemetry_quality"]["has_speed"] is False
    assert body["telemetry_quality"]["has_heading"] is False
    assert body["telemetry_quality"]["encoding_warning"] is not None

    amb = db.query(models.Ambulance).filter_by(tracker_id="AMB-NO-FAKE").first()
    assert amb.speed_kmh is None  # NEVER fake 0.0!
    assert amb.heading is None

    ev = db.query(models.AmbulanceEvent).filter_by(id=body["event_id"]).first()
    assert ev.location_name == "إشارة الجمهورية"  # Recovered from camera config!


def test_ai_detection_without_plate_or_tracker_id_works(client, db, ai_headers):
    _seed_intersection(db)
    r = client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "latitude": 30.0434,
            "longitude": 31.2357,
            "confidence": 0.91,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "success"
    assert body["ambulance_id"] is not None
    amb = db.query(models.Ambulance).filter_by(id=body["ambulance_id"]).first()
    assert amb.tracker_id == f"AMB-{amb.id}"
    assert not hasattr(amb, "plate_number")


def test_overpass_sync_detects_and_deduplicates_traffic_lights(client, db, monkeypatch):
    async def fake_fetch(south, west, north, east):
        return [
            {
                "osm_node_id": "99001122",
                "name": "OSM Tahrir Signal",
                "latitude": 30.0446,
                "longitude": 31.2359,
                "direction_label": "NB",
            },
            {
                "osm_node_id": "99001123",
                "name": "OSM Ramses Signal",
                "latitude": 30.0620,
                "longitude": 31.2460,
                "direction_label": "EB",
            },
        ]

    monkeypatch.setattr("app.routers.traffic.fetch_overpass_signals", fake_fetch)

    r1 = client.post(
        "/traffic/lights/sync-overpass",
        json={"south": 30.04, "west": 31.23, "north": 30.07, "east": 31.25},
    )
    assert r1.status_code == 200
    assert r1.json()["added_count"] == 2
    assert r1.json()["total_in_bounds"] == 2

    # Second sync must deduplicate by osm_node_id
    r2 = client.post(
        "/traffic/lights/sync-overpass",
        json={"south": 30.04, "west": 31.23, "north": 30.07, "east": 31.25},
    )
    assert r2.status_code == 200
    assert r2.json()["added_count"] == 0
    assert r2.json()["existing_count"] == 2

    r_map = client.get("/traffic/map")
    assert len(r_map.json()["traffic_lights"]) == 2


def test_ai_json_and_multipart_ingestion_dedup_and_telemetry(client, db, ai_headers):
    _seed_intersection(db)

    r = client.post(
        "/ai/events",
        headers=ai_headers,
        data={
            "plate_number": "amb-777",
            "latitude": "30.0434",
            "longitude": "31.2357",
            "confidence": "0.95",
            "speed_kmh": "72.5",
            "heading": "0.0",
            "camera_id": "cam_01",
            "location_name": "إشارة الجمهورية",
        },
        files={"image": ("frame.png", io.BytesIO(_make_png_bytes()), "image/png")},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "success"
    assert body["deduplicated"] is False
    assert body["traffic_action"]["opened_light"] == "Light A"

    r2 = client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "plate_number": "AMB-777",
            "latitude": 30.0435,
            "longitude": 31.2357,
            "confidence": 0.94,
            "speed_kmh": 75.0,
            "heading": 0.0,
            "camera_id": "cam_01",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["deduplicated"] is True
    assert db.query(models.AmbulanceEvent).count() == 1


def test_ai_outdated_location_rejected_and_valid_location_triggers_signals(client, db, ai_headers):
    _seed_intersection(db)
    now = models.utcnow()

    client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "plate_number": "AMB-LOC",
            "latitude": 30.0400,
            "longitude": 31.2357,
            "confidence": 0.9,
            "speed_kmh": 60.0,
            "heading": 0.0,
            "timestamp": now.isoformat(),
        },
    )

    old_ts = (now - timedelta(seconds=10)).isoformat()
    r_old = client.post(
        "/ai/ambulances/AMB-LOC/location",
        headers=ai_headers,
        json={"latitude": 30.0390, "longitude": 31.2357, "timestamp": old_ts},
    )
    assert r_old.status_code == 200
    assert r_old.json()["status"] == "stale_ignored"
    assert r_old.json()["updated"] is False

    new_ts = (now + timedelta(seconds=2)).isoformat()
    r_new = client.post(
        "/ai/ambulances/AMB-LOC/location",
        headers=ai_headers,
        json={
            "latitude": 30.0435,
            "longitude": 31.2357,
            "speed_kmh": 65.0,
            "heading": 0.0,
            "timestamp": new_ts,
        },
    )
    assert r_new.status_code == 200
    loc_body = r_new.json()
    assert loc_body["updated"] is True
    assert loc_body["nearest_light"] == "Light A"
    assert loc_body["light_state"] == "green"


def test_congestion_levels_orange_for_heavy_and_red_for_standstill(client, db, ai_headers):
    _, _, _, road = _seed_intersection(db)

    # Heavy congestion -> orange (NOT red!)
    r_heavy = client.post(
        f"/ai/roads/{road.id}/congestion",
        headers=ai_headers,
        json={"vehicle_count": 32, "average_speed_kmh": 14.0},
    )
    assert r_heavy.status_code == 200
    assert r_heavy.json()["congestion_level"] == "high"
    assert r_heavy.json()["color"] == "orange"
    assert r_heavy.json()["is_standstill"] is False

    # Standstill -> red
    r_stop = client.post(
        f"/ai/roads/{road.id}/congestion",
        headers=ai_headers,
        json={"vehicle_count": 38, "average_speed_kmh": 1.0, "is_standstill": True},
    )
    assert r_stop.status_code == 200
    assert r_stop.json()["congestion_level"] == "standstill"
    assert r_stop.json()["color"] == "red"
    assert r_stop.json()["is_standstill"] is True


def test_live_map_countdown_and_cors_for_frontend(client, db, ai_headers):
    _seed_intersection(db)

    # Verify empty map has zero ambulances (no static/mock markers!)
    r_empty = client.get("/traffic/map", headers={"Origin": "http://127.0.0.1:5501"})
    assert r_empty.status_code == 200
    assert r_empty.headers.get("access-control-allow-origin") == "http://127.0.0.1:5501"
    assert r_empty.json()["ambulances"] == []

    # Send real detection
    client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "tracker_id": "AMB-MAP",
            "latitude": 30.0435,
            "longitude": 31.2357,
            "confidence": 0.92,
            "speed_kmh": 55.0,
            "heading": 0.0,
        },
    )

    r = client.get("/traffic/map")
    assert r.status_code == 200
    data = r.json()
    assert data["ai_status"]["status"] == "online"
    assert len(data["traffic_lights"]) == 2
    light_a = data["traffic_lights"][0]
    assert light_a["state"] == "green"
    assert light_a["control_mode"] == "emergency"
    assert light_a["remaining_seconds"] is not None
    assert light_a["next_state"] == "yellow"
    assert len(data["ambulances"]) == 1
    assert data["ambulances"][0]["is_stale"] is False


def test_sse_stream_endpoint_sends_initial_snapshot_and_deltas(db):
    from app.routers.traffic import traffic_stream

    _seed_intersection(db)

    class _FakeRequest:
        def __init__(self):
            self.calls = 0

        async def is_disconnected(self):
            self.calls += 1
            return self.calls > 2

    async def _consume():
        resp = await traffic_stream(_FakeRequest())
        chunks = []
        async for chunk in resp.body_iterator:
            chunks.append(chunk)
            if len(chunks) == 1:
                await kafka_client.publish_traffic_update(
                    {"type": "ambulance_updated", "plate": "AMB-LIVE"}
                )
        return chunks

    chunks = asyncio.run(_consume())
    assert len(chunks) >= 2
    first = json.loads(chunks[0].removeprefix("data: ").strip())
    second = json.loads(chunks[1].removeprefix("data: ").strip())
    assert first["type"] == "snapshot"
    assert len(first["traffic_lights"]) == 2
    assert second["type"] == "ambulance_updated"
    assert realtime_hub.subscriber_count == 0


def test_kafka_unavailable_and_malformed_message_are_non_fatal(monkeypatch):
    monkeypatch.setattr(kafka_client.settings, "KAFKA_ENABLED", True)
    monkeypatch.setattr(kafka_client.settings, "KAFKA_BOOTSTRAP", "127.0.0.1:59999")
    asyncio.run(kafka_client.start_producer())
    assert kafka_client._producer is None

    asyncio.run(kafka_client._handle_raw_kafka_message(b"{not-valid-json"))
    asyncio.run(kafka_client._handle_raw_kafka_message(json.dumps({"latitude": 999}).encode()))


def test_ai_disconnection_monitor_and_admin_alert(db, monkeypatch):
    sent_alerts = []

    def fake_alert(subject, body, to_email=None):
        sent_alerts.append((subject, body))
        return True

    monkeypatch.setattr("app.services.notification_service.send_alert_email", fake_alert)

    ai_monitor.record_activity(models.utcnow() - timedelta(seconds=120))
    assert ai_monitor.check_timeout() == "offline"

    log_system_event(
        db,
        level="ERROR",
        category="ai_health",
        message="AI offline test",
        notify_admin=True,
    )
    db.commit()
    assert len(sent_alerts) == 1
    assert db.query(models.SystemLog).count() == 1


def test_simulated_route_passage_details_heartbeat_and_complete(client, db, ai_headers):
    _seed_intersection(db)

    # Heartbeat keeps AI status online and populates last_heartbeat_at
    hb = client.post("/ai/heartbeat", headers=ai_headers)
    assert hb.status_code == 200
    assert hb.json()["status"] == "online"
    assert hb.json()["last_heartbeat_at"] is not None

    route = [[30.0430, 31.2357], [30.0444, 31.2357], [30.0462, 31.2357]]
    # 1. Approach (simulated)
    r1 = client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "tracker_id": "SIM-101",
            "latitude": 30.0430,
            "longitude": 31.2357,
            "confidence": 0.95,
            "speed_kmh": 55.0,
            "heading": 0.0,
            "is_simulated": True,
            "route_waypoints": route,
        },
    )
    assert r1.status_code == 200
    assert r1.json()["traffic_action"]["opened_light_id"] is not None

    # 2. Enter intersection
    r2 = client.post(
        "/ai/ambulances/SIM-101/location",
        headers=ai_headers,
        json={
            "latitude": 30.0444,
            "longitude": 31.2357,
            "speed_kmh": 55.0,
            "heading": 0.0,
            "is_simulated": True,
            "route_waypoints": route,
        },
    )
    assert r2.status_code == 200

    # 3. Exit downstream -> confirms passage with detailed metadata
    r3 = client.post(
        "/ai/ambulances/SIM-101/location",
        headers=ai_headers,
        json={
            "latitude": 30.0462,
            "longitude": 31.2357,
            "speed_kmh": 60.0,
            "heading": 0.0,
            "is_simulated": True,
            "route_waypoints": route,
        },
    )
    assert r3.status_code == 200

    map_res = client.get("/traffic/map").json()
    amb = next(a for a in map_res["ambulances"] if a["tracker_id"] == "SIM-101")
    assert amb["is_simulated"] is True
    assert amb["route_waypoints"] == route

    light_a = map_res["traffic_lights"][0]
    assert light_a["passage_count"] == 1
    assert len(light_a["recent_passages"]) == 1
    p = light_a["recent_passages"][0]
    assert p["confirmed"] is True
    assert p["previous_signal_state"] in ("red", "green", "yellow")
    assert p["emergency_started_at"] is not None
    assert p["emergency_ended_at"] is not None

    # 4. Complete trip -> marks ambulance available
    comp = client.post("/ai/ambulances/SIM-101/complete", headers=ai_headers)
    assert comp.status_code == 200
    assert comp.json()["ambulance_status"] == "available"
