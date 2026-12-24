from datetime import timedelta

from app import models
from monitor_traffic import LiveMonitorState


def _seed_two_intersections(db):
    inter1 = models.Intersection(name="El-Gomhoreya", latitude=30.0442, longitude=31.2358)
    inter2 = models.Intersection(name="El-Abbassia", latitude=30.0494, longitude=31.2466)
    db.add_all([inter1, inter2])
    db.flush()

    l1 = models.TrafficLight(
        name="Gomhoreya-1",
        latitude=30.0441,
        longitude=31.2361,
        approach_heading=0.0,
        current_state="green",
    )
    l2 = models.TrafficLight(
        name="Gomhoreya-2",
        latitude=30.0436,
        longitude=31.2362,
        approach_heading=90.0,
        current_state="red",
    )
    l3 = models.TrafficLight(
        name="Abbassia-1",
        latitude=30.0495,
        longitude=31.2466,
        approach_heading=0.0,
        current_state="red",
    )
    db.add_all([l1, l2, l3])
    db.flush()

    db.add_all(
        [
            models.IntersectionLight(
                intersection_id=inter1.id, traffic_light_id=l1.id, phase_order=0, phase_group=0
            ),
            models.IntersectionLight(
                intersection_id=inter1.id, traffic_light_id=l2.id, phase_order=1, phase_group=1
            ),
            models.IntersectionLight(
                intersection_id=inter2.id, traffic_light_id=l3.id, phase_order=0, phase_group=0
            ),
        ]
    )
    inter1.active_light_id = l1.id
    inter2.active_light_id = l3.id
    db.commit()
    return inter1, inter2, l1, l2, l3


def test_traffic_stats_ingestion_validation_and_deduplication(client, db, ai_headers):
    inter1, _, l1, _, _ = _seed_two_intersections(db)
    now = models.utcnow()

    # Negative count rejected
    bad = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "counts": {"cars": -3}},
    )
    assert bad.status_code == 422

    # Valid aggregated counts
    r1 = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "event_id": "EVT-100",
            "timestamp": now.isoformat() + "Z",
            "source": "ai",
            "counts": {
                "persons": 12,
                "cars": 25,
                "motorcycles": 8,
                "buses": 2,
                "trucks": 3,
                "ambulances": 1,
            },
        },
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["status"] == "success"
    assert body1["traffic_light_id"] == l1.id
    assert body1["intersection_id"] == inter1.id
    assert body1["counts"]["cars"] == 25

    # Duplicate event_id must NOT inflate cumulative counts
    dup = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "event_id": "EVT-100",
            "timestamp": now.isoformat() + "Z",
            "source": "ai",
            "counts": {"cars": 25},
        },
    )
    assert dup.status_code == 200
    assert dup.json()["deduplicated"] is True

    # Individual detection objects with missing classes stay 0/null appropriately
    r2 = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "event_id": "EVT-101",
            "timestamp": (now + timedelta(seconds=2)).isoformat() + "Z",
            "counting_mode": "track_id",
            "detections": [
                {"class": "car", "track_id": "C1"},
                {"class": "car", "track_id": "C1"},  # same track_id in same event deduped
                {"class": "car", "track_id": "C2"},
                {"class": "person", "track_id": "P1"},
            ],
        },
    )
    assert r2.status_code == 200
    assert r2.json()["counts"]["cars"] == 2
    assert r2.json()["counts"]["persons"] == 1

    stats = client.get(f"/traffic/stats?traffic_light_id={l1.id}").json()
    assert stats["live_counts"]["cars"] == 2
    assert stats["cumulative_counts"]["cars"] == 27  # 25 + 2 (not 50!)
    assert stats["cumulative_counts"]["persons"] == 13  # 12 + 1
    assert stats["confirmed_ambulance_passages"] == 0


def test_camera_reassignment_and_stale_assignment_guard(
    client, db, ai_headers, admin_token, user_token
):
    inter1, inter2, l1, _, l3 = _seed_two_intersections(db)
    now = models.utcnow()

    # Non-admin cannot reassign camera
    forbidden = client.put(
        "/traffic/cameras/CAM-001/assignment",
        headers={"Authorization": f"Bearer {user_token}"},
        json={"intersection_id": inter2.id, "traffic_light_id": l3.id},
    )
    assert forbidden.status_code == 403

    # Initial stats on Signal 1 (assignment v1)
    r1 = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "assignment_version": 1,
            "event_id": "V1-01",
            "timestamp": now.isoformat() + "Z",
            "counts": {"cars": 10},
        },
    )
    assert r1.status_code == 200

    # Admin reassigns CAM-001 to El-Abbassia / Abbassia-1
    reassign = client.put(
        "/traffic/cameras/CAM-001/assignment",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"intersection_id": inter2.id, "traffic_light_id": l3.id},
    )
    assert reassign.status_code == 200
    assert reassign.json()["intersection_id"] == inter2.id
    assert reassign.json()["traffic_light_id"] == l3.id
    assert reassign.json()["assignment_version"] == 2

    # Delayed event from old assignment_version=1 must NOT update Abbassia-1
    delayed = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "assignment_version": 1,
            "event_id": "V1-LATE",
            "timestamp": (now + timedelta(seconds=1)).isoformat() + "Z",
            "counts": {"cars": 99},
        },
    )
    assert delayed.status_code == 200
    assert delayed.json()["status"] == "stale_assignment_ignored"

    stats_l3 = client.get(f"/traffic/stats?traffic_light_id={l3.id}").json()
    assert stats_l3["cumulative_counts"]["cars"] is None
    assert stats_l3["live_counts"]["cars"] is None

    # Signals list per intersection endpoint
    sigs = client.get(f"/traffic/intersections/{inter2.id}/signals").json()
    assert len(sigs) == 1
    assert sigs[0]["id"] == l3.id


def test_monitor_traffic_state_handles_sse_events():
    mon = LiveMonitorState()
    mon.apply_event(
        {
            "type": "snapshot",
            "ai_status": {"status": "online"},
            "intersections": [{"id": 1, "name": "El-Gomhoreya"}],
            "traffic_lights": [
                {"id": 1, "name": "Gomhoreya-1", "state": "green", "control_mode": "normal"}
            ],
            "camera_assignment": {
                "camera_id": "CAM-001",
                "assignment_version": 1,
                "intersection_id": 1,
                "intersection_name": "El-Gomhoreya",
                "traffic_light_id": 1,
                "signal_name": "Gomhoreya-1",
            },
            "traffic_stats": {
                "live_counts": {"cars": 5},
                "cumulative_counts": {"cars": 10},
                "confirmed_ambulance_passages": 1,
            },
        }
    )
    assert mon.backend_status == "ONLINE"
    assert mon.ai_status == "ONLINE"
    assert mon.cumulative_counts["cars"] == 10

    mon.apply_event(
        {
            "type": "traffic_statistics_updated",
            "traffic_light_id": 1,
            "live_counts": {"cars": 8, "persons": 4},
            "cumulative_counts": {"cars": 18, "persons": 4},
            "confirmed_ambulance_passages": 2,
        }
    )
    assert mon.live_counts["cars"] == 8
    assert mon.cumulative_counts["cars"] == 18
    assert mon.confirmed_passages == 2


def test_all_signals_dashboard_isolation_and_camera_frames(client, db, ai_headers, monkeypatch):
    from app.realtime import camera_frame_hub

    _, _, l1, l2, l3 = _seed_two_intersections(db)

    # 1. All 3 signals across both intersections must be listed regardless of CAM-001 assignment
    all_sigs = client.get("/traffic/signals").json()
    assert len(all_sigs) == 3
    assert {s["id"] for s in all_sigs} == {l1.id, l2.id, l3.id}

    # 2. Signal 3 has no camera assigned -> selecting its dashboard must NOT change CAM-001 assignment
    d3 = client.get(f"/traffic/signals/{l3.id}/dashboard").json()
    assert d3["signal"]["id"] == l3.id
    assert d3["camera"]["is_assigned"] is False
    assert d3["camera"]["stream_status"] == "no_camera"
    assert d3["ambulances"] == []

    assign = client.get("/traffic/cameras/CAM-001/assignment").json()
    assert assign["traffic_light_id"] == l1.id

    # 3. Ambulance approaching & passing l1 appears on l1 dashboard ONLY, not l2 or l3
    client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "tracker_id": "AMB-SIG1",
            "latitude": 30.0432,
            "longitude": 31.2361,
            "confidence": 0.94,
            "speed_kmh": 50.0,
            "heading": 0.0,
        },
    )
    client.post(
        "/ai/ambulances/AMB-SIG1/location",
        headers=ai_headers,
        json={"latitude": 30.0441, "longitude": 31.2361, "speed_kmh": 50.0, "heading": 0.0},
    )
    client.post(
        "/ai/ambulances/AMB-SIG1/location",
        headers=ai_headers,
        json={"latitude": 30.0458, "longitude": 31.2361, "speed_kmh": 55.0, "heading": 0.0},
    )

    d1 = client.get(f"/traffic/signals/{l1.id}/dashboard").json()
    d2 = client.get(f"/traffic/signals/{l2.id}/dashboard").json()
    assert len(d1["ambulances"]) == 1
    assert d1["ambulances"][0]["emergency_status"] == "passed"
    assert d1["ambulances"][0]["confirmed_passage_at"] is not None
    assert d1["signal"]["passage_count"] == 1
    assert len(d1["history"]) >= 2
    assert d2["ambulances"] == []

    # 4. Camera frame ingestion: invalid bytes rejected, valid JPEG accepted & streamed
    bad_frame = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("bad.jpg", b"not-a-jpeg", "image/jpeg")},
    )
    assert bad_frame.status_code == 400

    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (32, 32), color=(0, 128, 255)).save(buf, format="JPEG")
    jpeg_bytes = buf.getvalue()
    ok_frame = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("frame.jpg", jpeg_bytes, "image/jpeg")},
    )
    assert ok_frame.status_code == 200
    assert ok_frame.json()["frame_seq"] == 1

    cam_status = client.get("/traffic/cameras/CAM-001/status").json()
    assert cam_status["stream_status"] == "streaming"

    fetched_frame = client.get("/traffic/cameras/CAM-001/frame")
    assert fetched_frame.status_code == 200
    assert fetched_frame.content == jpeg_bytes

    # 5. Stale frame -> disconnected state
    camera_frame_hub._meta["CAM-001"]["received_at"] -= timedelta(seconds=30)
    cam_status_stale = client.get("/traffic/cameras/CAM-001/status").json()
    assert cam_status_stale["stream_status"] == "disconnected"


def test_camera_health_independent_from_ai_and_phase_mode_transitions(client, db, ai_headers):
    from io import BytesIO
    from PIL import Image
    from app.realtime import ai_monitor, camera_frame_hub
    from app.services import traffic_service

    _, _, l1, l2, _ = _seed_two_intersections(db)

    # Generate a real valid JPEG using Pillow (simulating OpenCV imencode output)
    buf = BytesIO()
    Image.new("RGB", (64, 48), color=(20, 120, 220)).save(buf, format="JPEG")
    real_jpeg = buf.getvalue()

    # Corrupt JPEG (valid header, invalid body) must be rejected with 400
    corrupt_resp = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("corrupt.jpg", b"\xff\xd8\xff\xe0corrupt-data", "image/jpeg")},
    )
    assert corrupt_resp.status_code == 400

    # Valid frame streams without falsely marking AI model as healthy/online
    frame_resp = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("frame.jpg", real_jpeg, "image/jpeg")},
    )
    assert frame_resp.status_code == 200
    assert ai_monitor.status == "unknown"

    # Camera timeout transitions to disconnected, then new frame restores streaming
    camera_frame_hub._meta["CAM-001"]["received_at"] -= timedelta(seconds=30)
    timeouts = camera_frame_hub.check_timeouts()
    assert len(timeouts) == 1
    assert timeouts[0]["stream_status"] == "disconnected"

    reconn = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("frame.jpg", real_jpeg, "image/jpeg")},
    )
    assert reconn.status_code == 200
    assert client.get("/traffic/cameras/CAM-001/status").json()["stream_status"] == "streaming"

    # Ambulance approaching l2 (currently red) -> Phase/Mode becomes Emergency Active, passages=0
    ev = client.post(
        "/ai/events",
        headers=ai_headers,
        json={
            "tracker_id": "AMB-DASH-2",
            "latitude": 30.0430,
            "longitude": 31.2362,
            "confidence": 0.95,
            "speed_kmh": 45.0,
            "heading": 90.0,
        },
    )
    assert ev.status_code == 200
    d2_approach = client.get(f"/traffic/signals/{l2.id}/dashboard").json()
    assert d2_approach["traffic_stats"]["detected_ambulances_count"] == 1
    assert d2_approach["traffic_stats"]["live_counts"]["ambulances"] == 1
    assert d2_approach["traffic_stats"]["confirmed_ambulance_passages"] == 0
    assert d2_approach["passages"] == []

    # Advance clearance ticks so l2 turns green -> Emergency Active
    inter = db.query(models.Intersection).first()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    d2_active = client.get(f"/traffic/signals/{l2.id}/dashboard").json()
    assert d2_active["signal"]["state"] == "green"
    assert d2_active["signal"]["phase_mode_label"] == "Emergency Active"
    assert d2_active["traffic_stats"]["confirmed_ambulance_passages"] == 0

    # Enter + exit l2 -> Confirmed passage, Phase/Mode = Emergency Passage Confirmed
    client.post(
        "/ai/ambulances/AMB-DASH-2/location",
        headers=ai_headers,
        json={"latitude": 30.0436, "longitude": 31.2362, "speed_kmh": 50.0, "heading": 90.0},
    )
    client.post(
        "/ai/ambulances/AMB-DASH-2/location",
        headers=ai_headers,
        json={"latitude": 30.0436, "longitude": 31.2382, "speed_kmh": 55.0, "heading": 90.0},
    )
    d2_passed = client.get(f"/traffic/signals/{l2.id}/dashboard").json()
    assert d2_passed["traffic_stats"]["confirmed_ambulance_passages"] == 1
    assert len(d2_passed["passages"]) == 1
    assert d2_passed["signal"]["phase_mode_label"] == "Emergency Passage Confirmed"

    # Signal 1 remains isolated
    d1_iso = client.get(f"/traffic/signals/{l1.id}/dashboard").json()
    assert d1_iso["traffic_stats"]["confirmed_ambulance_passages"] == 0
    assert d1_iso["passages"] == []


def test_monitor_all_signals_script_and_ai_health_separation(client, db, ai_headers, capsys):
    from monitor_all_signals import AllSignalsMonitor

    _, _, l1, l2, l3 = _seed_two_intersections(db)
    mon = AllSignalsMonitor("http://127.0.0.1:8000")
    mon.handle_sse_payload(
        {
            "type": "snapshot",
            "intersections": [
                {"id": 1, "name": "El-Gomhoreya"},
                {"id": 2, "name": "El-Abbassia"},
            ],
            "traffic_lights": [
                {"id": l1.id, "name": l1.name, "state": "green"},
                {"id": l2.id, "name": l2.name, "state": "red"},
                {"id": l3.id, "name": l3.name, "state": "red"},
            ],
        }
    )
    mon.handle_sse_payload(
        {
            "type": "light_state_changed",
            "light_id": l2.id,
            "name": l2.name,
            "previous_state": "red",
            "state": "green",
            "phase_mode_label": "Emergency Active",
            "remaining_seconds": 60,
        }
    )
    mon.handle_sse_payload(
        {
            "type": "ambulance_event",
            "event_id": 501,
            "ambulance": {"id": 4, "tracker_id": "AMB-4"},
            "traffic_action": {
                "opened_light_id": l2.id,
                "opened_light": l2.name,
                "intersection_id": 1,
                "closed_lights": [l1.name],
                "mode": "emergency",
                "operation_id": 24,
                "operation_status": "active",
                "green_seconds": 60,
            },
        }
    )
    # Duplicate event_id 501 must not print twice
    mon.handle_sse_payload(
        {
            "type": "ambulance_event",
            "event_id": 501,
            "ambulance": {"id": 4, "tracker_id": "AMB-4"},
            "traffic_action": {"opened_light_id": l2.id},
        }
    )
    out = capsys.readouterr().out
    assert "SIGNAL UPDATE" in out
    assert "RED -> GREEN" in out
    assert out.count("AMBULANCE DETECTED (Event #501)") == 1

    # /ai/health separates ai_connection from camera_streams
    health = client.get("/ai/health", headers=ai_headers).json()
    assert "ai_connection" in health
    assert "camera_streams" in health
    assert health["ai_connection"]["status"] == "unknown"


def test_prerecorded_and_live_sessions_isolation_and_track_id_counting(client, db, ai_headers):
    from io import BytesIO
    from PIL import Image

    _, _, l1, _, _ = _seed_two_intersections(db)
    buf = BytesIO()
    Image.new("RGB", (32, 32), color=(10, 150, 80)).save(buf, format="JPEG")
    real_jpeg = buf.getvalue()

    # === Test A: Two Pre-recorded Videos ===
    s1 = client.post(
        "/ai/sessions/start",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "source_type": "prerecorded", "source_name": "video1.mp4"},
    ).json()
    assert s1["status"] == "active"
    assert s1["source_type"] == "prerecorded"

    f1 = client.post(
        "/ai/cameras/CAM-001/frame",
        headers=ai_headers,
        files={"frame": ("frame.jpg", real_jpeg, "image/jpeg")},
        data={"source": "ai", "source_type": "prerecorded", "session_id": s1["session_uid"]},
    ).json()
    assert f1["session_id"] == s1["session_uid"]

    # Send all 6 classes with known values: Persons=12, Cars=8, Motorcycles=4, Buses=2, Trucks=3, Ambulances=1
    st1 = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "session_id": s1["session_uid"],
            "event_id": "VID1-001",
            "source": "ai",
            "source_type": "prerecorded",
            "counting_mode": "track_id",
            "counts": {
                "persons": 12,
                "cars": 8,
                "motorcycles": 4,
                "buses": 2,
                "trucks": 3,
                "ambulances": 1,
            },
        },
    ).json()
    assert st1["session_id"] == s1["session_uid"]

    dash1 = client.get(f"/traffic/signals/{l1.id}/dashboard").json()
    assert dash1["traffic_stats"]["live_counts"] == {
        "persons": 12,
        "cars": 8,
        "motorcycles": 4,
        "buses": 2,
        "trucks": 3,
        "ambulances": 1,
    }
    assert dash1["traffic_stats"]["cumulative_counts"] == {
        "persons": 12,
        "cars": 8,
        "motorcycles": 4,
        "buses": 2,
        "trucks": 3,
        "ambulances": 1,
    }

    # Stop Video 1
    stop1 = client.post(f"/ai/sessions/{s1['session_uid']}/stop", headers=ai_headers).json()
    assert stop1["status"] == "completed"

    # Start Video 2 -> new session, completely isolated from Video 1
    s2 = client.post(
        "/ai/sessions/start",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "source_type": "prerecorded", "source_name": "video2.mp4"},
    ).json()
    assert s2["session_uid"] != s1["session_uid"]

    dash2_empty = client.get(f"/traffic/signals/{l1.id}/dashboard").json()
    assert dash2_empty["traffic_stats"]["live_counts"]["cars"] is None
    assert dash2_empty["traffic_stats"]["cumulative_counts"]["cars"] is None

    # Repeated track_ids across 2 consecutive frames in Video 2 must NOT inflate cumulative counts!
    client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "session_id": s2["session_uid"],
            "event_id": "VID2-F1",
            "counting_mode": "track_id",
            "detections": [
                {"class": "car", "track_id": "T-1"},
                {"class": "car", "track_id": "T-2"},
                {"class": "person", "track_id": "P-1"},
            ],
        },
    )
    client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "session_id": s2["session_uid"],
            "event_id": "VID2-F2",
            "counting_mode": "track_id",
            "detections": [
                {"class": "car", "track_id": "T-1"},  # same car in next frame!
                {"class": "car", "track_id": "T-2"},  # same car in next frame!
                {"class": "truck", "track_id": "TR-1"},
            ],
        },
    )
    dash2 = client.get(f"/traffic/signals/{l1.id}/dashboard").json()
    assert dash2["traffic_stats"]["cumulative_counts"]["cars"] == 2
    assert dash2["traffic_stats"]["cumulative_counts"]["persons"] == 1
    assert dash2["traffic_stats"]["cumulative_counts"]["trucks"] == 1

    # Session 1 remains preserved in history
    hist_dash1 = client.get(
        f"/traffic/signals/{l1.id}/dashboard?session_id={s1['id']}"
    ).json()
    assert hist_dash1["traffic_stats"]["cumulative_counts"]["cars"] == 8
    assert hist_dash1["traffic_stats"]["cumulative_counts"]["persons"] == 12

    # === Test B & C: Live Stream + Reconnection ===
    live1 = client.post(
        "/ai/sessions/start",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "source_type": "live", "source_name": "camera:0"},
    ).json()
    # Reconnecting live stream reuses the exact same active live session
    live_reconn = client.post(
        "/ai/sessions/start",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "source_type": "live", "source_name": "camera:0"},
    ).json()
    assert live_reconn["session_uid"] == live1["session_uid"]

    stop_live = client.post(
        f"/ai/sessions/{live1['session_uid']}/stop", headers=ai_headers
    ).json()
    assert stop_live["status"] == "completed"


def test_multi_intersection_priority_handoff_and_restoration(client, db, ai_headers):
    """
    Verify sequential ambulance movement across 2 intersections (~600m apart):
    1. Approaching Intersection 1 -> Int1 route signal GREEN, conflicting RED; Int2 stays normal.
    2. Entering Int1 -> Int1 stays active.
    3. Exiting Int1 and approaching Int2 -> Int1 confirms passage & restores normal; Int2 turns GREEN.
    4. Exiting Int2 -> Int2 confirms passage & restores normal.
    """
    from app.services import traffic_service

    inter1 = models.Intersection(name="Intersection 1", latitude=30.0400, longitude=31.2360)
    inter2 = models.Intersection(name="Intersection 2", latitude=30.0460, longitude=31.2360)
    db.add_all([inter1, inter2])
    db.flush()

    i1_nb = models.TrafficLight(
        name="Int1-NB", latitude=30.0400, longitude=31.2360, approach_heading=0.0, current_state="red"
    )
    i1_eb = models.TrafficLight(
        name="Int1-EB", latitude=30.0401, longitude=31.2361, approach_heading=90.0, current_state="green"
    )
    i2_nb = models.TrafficLight(
        name="Int2-NB", latitude=30.0460, longitude=31.2360, approach_heading=0.0, current_state="red"
    )
    i2_eb = models.TrafficLight(
        name="Int2-EB", latitude=30.0461, longitude=31.2361, approach_heading=90.0, current_state="green"
    )
    db.add_all([i1_nb, i1_eb, i2_nb, i2_eb])
    db.flush()
    db.add_all(
        [
            models.IntersectionLight(intersection_id=inter1.id, traffic_light_id=i1_nb.id, phase_order=0, phase_group=0),
            models.IntersectionLight(intersection_id=inter1.id, traffic_light_id=i1_eb.id, phase_order=1, phase_group=1),
            models.IntersectionLight(intersection_id=inter2.id, traffic_light_id=i2_nb.id, phase_order=0, phase_group=0),
            models.IntersectionLight(intersection_id=inter2.id, traffic_light_id=i2_eb.id, phase_order=1, phase_group=1),
        ]
    )
    inter1.active_light_id = i1_eb.id
    inter2.active_light_id = i2_eb.id
    db.commit()

    def _advance_clearance():
        for _ in range(2):
            for inter in (inter1, inter2):
                db.refresh(inter)
                if inter.phase_state in ("yellow_clearance", "all_red"):
                    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
            db.commit()
            traffic_service.tick_traffic_lights(db)
            db.commit()

    # Stage 1: Approach Int1 from south (heading 0=N)
    r1 = client.post(
        "/ai/events",
        headers=ai_headers,
        json={"tracker_id": "AMB-ROUTE", "latitude": 30.0380, "longitude": 31.2360, "confidence": 0.95, "speed_kmh": 50.0, "heading": 0.0},
    ).json()
    assert r1["traffic_action"]["intersection_id"] == inter1.id
    _advance_clearance()
    db.refresh(i1_nb); db.refresh(i1_eb); db.refresh(i2_nb); db.refresh(i2_eb); db.refresh(inter1); db.refresh(inter2)
    assert i1_nb.current_state == "green"
    assert i1_eb.current_state == "red"
    assert inter1.is_emergency_mode is True
    assert inter2.is_emergency_mode is False
    assert i2_eb.current_state == "green"  # Int2 still in normal cycle

    # Stage 2: Inside Int1
    client.post(
        "/ai/ambulances/AMB-ROUTE/location",
        headers=ai_headers,
        json={"latitude": 30.0400, "longitude": 31.2360, "speed_kmh": 50.0, "heading": 0.0},
    )
    db.refresh(i1_nb)
    assert i1_nb.current_state == "green"

    # Stage 3: Exit Int1 downstream (30.0422 -> ~244m north of Int1, ~422m south of Int2)
    r3 = client.post(
        "/ai/ambulances/AMB-ROUTE/location",
        headers=ai_headers,
        json={"latitude": 30.0422, "longitude": 31.2360, "speed_kmh": 55.0, "heading": 0.0},
    ).json()
    assert r3["traffic_action"]["intersection_id"] == inter2.id
    _advance_clearance()
    db.refresh(inter1); db.refresh(inter2); db.refresh(i2_nb); db.refresh(i2_eb)
    assert inter1.is_emergency_mode is False
    assert inter1.phase_state == "normal"
    assert inter2.is_emergency_mode is True
    assert i2_nb.current_state == "green"
    assert i2_eb.current_state == "red"

    # Stage 4: Enter and exit Int2 -> Int2 confirms passage and restores normal cycle
    client.post(
        "/ai/ambulances/AMB-ROUTE/location",
        headers=ai_headers,
        json={"latitude": 30.0460, "longitude": 31.2360, "speed_kmh": 55.0, "heading": 0.0},
    )
    client.post(
        "/ai/ambulances/AMB-ROUTE/location",
        headers=ai_headers,
        json={"latitude": 30.0480, "longitude": 31.2360, "speed_kmh": 60.0, "heading": 0.0},
    )
    _advance_clearance()
    db.refresh(inter2)
    assert inter2.is_emergency_mode is False
    assert inter2.phase_state == "normal"
    assert db.query(models.AmbulancePassage).count() == 2


def test_traffic_stats_live_stream_flexible_payloads(client, db, ai_headers):
    _seed_two_intersections(db)

    # Empty detections list (0 objects in live frame) must succeed, not 422
    r_empty = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={"camera_id": "CAM-001", "source_type": "live", "detections": []},
    )
    assert r_empty.status_code == 200
    assert r_empty.json()["counts"]["cars"] == 0

    # Integer track_id and non-canonical source="yolo" must succeed
    r_int_track = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "source": "yolo",
            "counting_mode": "track_id",
            "detections": [
                {"class": "car", "track_id": 101, "confidence": 0.92},
                {"class": "person", "track_id": 202, "confidence": 0.88},
            ],
        },
    )
    assert r_int_track.status_code == 200
    assert r_int_track.json()["counts"]["cars"] == 1
    assert r_int_track.json()["counts"]["persons"] == 1
    assert r_int_track.json()["source"] == "ai"

    # Singular count keys (person, car, etc.) must map cleanly
    r_singular = client.post(
        "/ai/traffic-stats",
        headers=ai_headers,
        json={
            "camera_id": "CAM-001",
            "counts": {
                "person": 3,
                "car": 5,
                "motorcycle": 2,
                "bus": 1,
                "truck": 1,
                "ambulance": 1,
            },
        },
    )
    assert r_singular.status_code == 200
    c = r_singular.json()["counts"]
    assert (c["persons"], c["cars"], c["motorcycles"], c["buses"], c["trucks"], c["ambulances"]) == (3, 5, 2, 1, 1, 1)
