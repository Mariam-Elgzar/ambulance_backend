from datetime import timedelta

from app import models
from app.services import traffic_service


def _create_intersection_with_two_lights(
    db,
    name="Intersection 1",
    l1_coords=(30.0444, 31.2357),
    l2_coords=(30.0445, 31.2358),
    l1_state="green",
    l2_state="red",
    l1_heading=0.0,
    l2_heading=90.0,
    same_group=False,
):
    now = models.utcnow()
    inter = models.Intersection(
        name=name,
        latitude=(l1_coords[0] + l2_coords[0]) / 2,
        longitude=(l1_coords[1] + l2_coords[1]) / 2,
        phase_state="normal",
        phase_started_at=now,
    )
    db.add(inter)
    db.flush()

    l1 = models.TrafficLight(
        name=f"{name} - North",
        latitude=l1_coords[0],
        longitude=l1_coords[1],
        approach_heading=l1_heading,
        current_state=l1_state,
        default_green_seconds=60,
        current_green_seconds=60,
        state_entered_at=now,
    )
    l2 = models.TrafficLight(
        name=f"{name} - East",
        latitude=l2_coords[0],
        longitude=l2_coords[1],
        approach_heading=l2_heading,
        current_state=l2_state,
        default_green_seconds=60,
        current_green_seconds=60,
        state_entered_at=now,
    )
    db.add_all([l1, l2])
    db.flush()

    db.add_all([
        models.IntersectionLight(
            intersection_id=inter.id,
            traffic_light_id=l1.id,
            phase_order=0,
            phase_group=0,
        ),
        models.IntersectionLight(
            intersection_id=inter.id,
            traffic_light_id=l2.id,
            phase_order=1,
            phase_group=0 if same_group else 1,
        ),
    ])
    if l1_state == "green":
        inter.active_light_id = l1.id
    elif l2_state == "green":
        inter.active_light_id = l2.id
    db.commit()
    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    return inter, l1, l2


def test_normal_cycle_prevents_conflicting_greens_and_uses_yellow_all_red(db):
    inter, l1, l2 = _create_intersection_with_two_lights(
        db, l1_state="green", l2_state="green"
    )
    l1.state_entered_at = models.utcnow() - timedelta(seconds=61)
    db.commit()

    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    db.refresh(inter)
    assert l1.current_state == "yellow"
    assert l2.current_state == "red"
    assert inter.phase_state == "yellow_clearance"

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    db.refresh(inter)
    assert l1.current_state == "red"
    assert l2.current_state == "red"
    assert inter.phase_state == "all_red"

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    db.refresh(inter)
    assert l1.current_state == "red"
    assert l2.current_state == "green"
    assert inter.phase_state == "normal"


def test_non_conflicting_same_phase_group_lights_can_share_green(db):
    inter, l1, l2 = _create_intersection_with_two_lights(
        db,
        name="Parallel Inter",
        l1_state="red",
        l2_state="red",
        l1_heading=0.0,
        l2_heading=180.0,
        same_group=True,
    )
    amb = traffic_service.register_ambulance(
        "AMB-PAR", 30.0434, 31.2357, speed_kmh=50.0, heading=0.0, db=db
    )
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    assert l1.current_state == "green"
    assert l2.current_state == "green"


def test_conflicting_emergency_runs_yellow_and_all_red_clearance(db):
    inter, l1, l2 = _create_intersection_with_two_lights(db, l1_state="green", l2_state="red")

    amb = traffic_service.register_ambulance(
        "AMB-001", 30.0445, 31.2348, speed_kmh=50.0, heading=90.0, db=db
    )
    action, _ = traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    db.refresh(l1)
    db.refresh(l2)
    db.refresh(inter)
    assert action["opened_light_id"] == l2.id
    assert action["mode"] == "clearing"
    assert l1.current_state == "yellow"
    assert l2.current_state == "red"

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    db.refresh(inter)
    assert l1.current_state == "red"
    assert l2.current_state == "green"
    assert l2.is_emergency_override is True
    assert l1.is_emergency_override is True


def test_two_ambulances_different_intersections_do_not_interfere(db):
    _create_intersection_with_two_lights(
        db, name="Inter 1", l1_coords=(30.0444, 31.2357), l2_coords=(30.0445, 31.2358), l1_state="red", l2_state="red"
    )
    _create_intersection_with_two_lights(
        db, name="Inter 2", l1_coords=(30.0800, 31.3300), l2_coords=(30.0801, 31.3301), l1_state="red", l2_state="red"
    )

    amb1 = traffic_service.register_ambulance("AMB-A", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db)
    a1, _ = traffic_service.on_ambulance_moved(amb1, db)
    amb2 = traffic_service.register_ambulance("AMB-B", 30.0790, 31.3300, speed_kmh=50, heading=0, db=db)
    a2, _ = traffic_service.on_ambulance_moved(amb2, db)
    db.commit()

    l1 = db.query(models.TrafficLight).filter(models.TrafficLight.id == a1["opened_light_id"]).first()
    l2 = db.query(models.TrafficLight).filter(models.TrafficLight.id == a2["opened_light_id"]).first()
    assert l1.current_state == "green"
    assert l2.current_state == "green"


def test_two_ambulances_same_intersection_and_exact_once_passages(db):
    inter, l1, l2 = _create_intersection_with_two_lights(
        db, l1_state="red", l2_state="red", l1_heading=0.0, l2_heading=90.0
    )

    amb_a = traffic_service.register_ambulance("AMB-A", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db)
    traffic_service.on_ambulance_moved(amb_a, db)
    amb_b = traffic_service.register_ambulance("AMB-B", 30.0424, 31.2357, speed_kmh=50, heading=0, db=db)
    traffic_service.on_ambulance_moved(amb_b, db)
    amb_c = traffic_service.register_ambulance("AMB-C", 30.0445, 31.2348, speed_kmh=50, heading=90, db=db)
    action_c, _ = traffic_service.on_ambulance_moved(amb_c, db)
    db.commit()

    assert action_c["operation_status"] == "queued"
    db.refresh(l1)
    assert l1.current_state == "green"

    # Amb A passes -> counted ONCE, but l1 stays green for Amb B
    amb_a.latitude = 30.0500
    traffic_service.on_ambulance_moved(amb_a, db)
    # Repeated move far away must NOT double-count Amb A!
    amb_a.latitude = 30.0510
    traffic_service.on_ambulance_moved(amb_a, db)
    db.commit()

    assert db.query(models.AmbulancePassage).filter(models.AmbulancePassage.ambulance_id == amb_a.id).count() == 1
    db.refresh(l1)
    assert l1.current_state == "green"

    # Amb B approaches the intersection (entry evidence) then passes -> total passages = 2.
    amb_b.latitude = 30.0434
    traffic_service.on_ambulance_moved(amb_b, db)
    amb_b.latitude = 30.0500
    traffic_service.on_ambulance_moved(amb_b, db)
    db.commit()
    assert db.query(models.AmbulancePassage).count() == 2

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l2)
    assert l2.current_state == "green"


def test_emergency_timeout_does_not_count_as_passage(db):
    inter, l1, l2 = _create_intersection_with_two_lights(db, l1_state="red", l2_state="red")
    amb = traffic_service.register_ambulance("AMB-TO", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db)
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    amb.last_seen = models.utcnow() - timedelta(seconds=45)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    # Timeout expires operation without counting a passage!
    assert db.query(models.AmbulancePassage).count() == 0

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    db.refresh(inter)
    assert inter.is_emergency_mode is False
    assert inter.phase_state == "normal"


def test_pedestrian_priority_activation_and_emergency_safe_preemption(db):
    inter, l1, l2 = _create_intersection_with_two_lights(db, l1_state="green", l2_state="red")
    # Vehicle green has already run >= 15s (prevent starvation check)
    l1.state_entered_at = models.utcnow() - timedelta(seconds=20)
    road = models.Road(
        name="Low Traffic Road",
        traffic_light_id=l1.id,
        intersection_id=inter.id,
        congestion_level="low",
        vehicle_count=2,
        last_observation_at=models.utcnow(),
    )
    db.add(road)
    db.commit()

    # Waiting pedestrians detected -> starts yellow clearance -> all_red -> WALK (40s)
    res, _ = traffic_service.handle_pedestrian_observation(
        intersection_id=inter.id,
        crossing_id=None,
        traffic_light_id=None,
        pedestrians_present=True,
        waiting_count=3,
        crossing_occupied=False,
        confidence=0.92,
        camera_id="ped_cam_1",
        observed_at=models.utcnow(),
        db=db,
    )
    db.commit()
    assert res["activated_priority"] is True
    db.refresh(l1)
    db.refresh(inter)
    assert l1.current_state == "yellow"

    # Yellow -> All-Red -> Pedestrian WALK
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    crossing = db.query(models.PedestrianCrossing).filter_by(intersection_id=inter.id).first()
    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    assert inter.phase_state == "pedestrian"
    assert crossing.pedestrian_state == "WALK"
    assert l1.current_state == "red"
    assert l2.current_state == "red"

    # Emergency arrives during active WALK -> MUST NOT jump straight to green! Goes ped_clearance -> all_red -> green
    amb = traffic_service.register_ambulance("AMB-PED", 30.0434, 31.2357, speed_kmh=60, heading=0, db=db)
    action, _ = traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(crossing)
    db.refresh(inter)
    db.refresh(l1)
    assert action["mode"] == "clearing"
    assert crossing.pedestrian_state == "CLEARANCE"
    assert inter.phase_state == "ped_clearance"
    assert l1.current_state == "red"

    # Finish ped_clearance -> all_red -> l1 green
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(crossing)
    assert crossing.pedestrian_state == "DONT_WALK"
    assert l1.current_state == "green"


def test_pedestrian_blocked_when_traffic_is_high(db):
    inter, l1, _ = _create_intersection_with_two_lights(db, l1_state="green", l2_state="red")
    l1.state_entered_at = models.utcnow() - timedelta(seconds=20)
    db.add(
        models.Road(
            name="Busy Road",
            traffic_light_id=l1.id,
            intersection_id=inter.id,
            congestion_level="high",
            vehicle_count=35,
            last_observation_at=models.utcnow(),
        )
    )
    db.commit()

    res, _ = traffic_service.handle_pedestrian_observation(
        intersection_id=inter.id,
        crossing_id=None,
        traffic_light_id=None,
        pedestrians_present=True,
        waiting_count=4,
        crossing_occupied=False,
        confidence=0.9,
        camera_id=None,
        observed_at=models.utcnow(),
        db=db,
    )
    db.commit()
    assert res["activated_priority"] is False
    db.refresh(inter)
    assert inter.phase_state == "normal"


def test_higher_priority_ambulance_preempts_via_yellow_and_all_red(db):
    inter, l1, l2 = _create_intersection_with_two_lights(
        db, l1_state="red", l2_state="red", l1_heading=0.0, l2_heading=90.0
    )
    amb_low = traffic_service.register_ambulance(
        "AMB-LOWP", 30.0434, 31.2357, speed_kmh=50, heading=0, priority=1, db=db
    )
    traffic_service.on_ambulance_moved(amb_low, db)
    db.commit()

    amb_high = traffic_service.register_ambulance(
        "AMB-HIGHP", 30.0445, 31.2348, speed_kmh=50, heading=90, priority=4, db=db
    )
    action, _ = traffic_service.on_ambulance_moved(amb_high, db)
    db.commit()
    db.refresh(l1)
    assert action["mode"] == "clearing"
    assert l1.current_state == "yellow"

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(l1)
    db.refresh(l2)
    assert l1.current_state == "red"
    assert l2.current_state == "green"


def test_startup_recovery_clears_stale_overrides(db):
    inter, l1, l2 = _create_intersection_with_two_lights(db, l1_state="green", l2_state="green")
    amb = models.Ambulance(
        tracker_id="AMB-OLD",
        latitude=30.0444,
        longitude=31.2357,
        status="en_route",
        last_seen=models.utcnow() - timedelta(minutes=10),
    )
    db.add(amb)
    db.flush()
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=l1.id,
        status="active",
        override_expires_at=models.utcnow() - timedelta(minutes=5),
    )
    l1.is_emergency_override = True
    inter.is_emergency_mode = True
    db.add(op)
    db.commit()

    traffic_service.reconcile_intersections_on_startup(db)
    db.commit()
    db.refresh(op)
    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    assert op.status == "expired"
    assert inter.is_emergency_mode is False
    assert sum(1 for l in (l1, l2) if l.current_state != "red") <= 1


def test_ambulance_extended_green_time_and_return_to_default_after_pass(db):
    inter, l1, l2 = _create_intersection_with_two_lights(
        db, l1_state="red", l2_state="red", l1_heading=0.0, l2_heading=90.0
    )
    l1.congestion_level = "high"
    db.commit()

    amb = traffic_service.register_ambulance(
        "AMB-EXT", 30.0434, 31.2357, speed_kmh=40.0, heading=0.0, db=db
    )
    action, _ = traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(l1)
    assert action["green_seconds"] >= 60
    assert l1.current_green_seconds >= 60
    assert l1.current_state == "green"
    assert l1.is_emergency_override is True

    # Enter intersection, then exit downstream -> transitions yellow -> all_red -> normal cycle
    amb.latitude = 30.0444
    traffic_service.on_ambulance_moved(amb, db)
    amb.latitude = 30.0465
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(l1)
    db.refresh(inter)
    assert l1.current_state == "yellow"
    assert inter.phase_state == "yellow_clearance"

    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()
    inter.clearance_ends_at = models.utcnow() - timedelta(seconds=1)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    assert inter.is_emergency_mode is False
    assert inter.phase_state == "normal"
    assert l1.is_emergency_override is False
    assert l2.is_emergency_override is False
    assert sum(1 for l in (l1, l2) if l.current_state == "green") == 1
