from datetime import timedelta
import threading

import pytest
from sqlalchemy.exc import IntegrityError

from app import models
from app.database import SessionLocal
from app.services import traffic_service


def _make_intersection(db, l1_state="red", l2_state="red", l1_heading=0.0, l2_heading=90.0):
    now = models.utcnow()
    inter = models.Intersection(
        name="Lifecycle Inter",
        latitude=30.04445,
        longitude=31.23575,
        phase_state="normal",
        phase_started_at=now,
    )
    db.add(inter)
    db.flush()

    l1 = models.TrafficLight(
        name="Lifecycle North",
        latitude=30.0444,
        longitude=31.2357,
        approach_heading=l1_heading,
        current_state=l1_state,
        default_green_seconds=60,
        current_green_seconds=60,
        state_entered_at=now,
    )
    l2 = models.TrafficLight(
        name="Lifecycle East",
        latitude=30.0445,
        longitude=31.2358,
        approach_heading=l2_heading,
        current_state=l2_state,
        default_green_seconds=60,
        current_green_seconds=60,
        state_entered_at=now,
    )
    db.add_all([l1, l2])
    db.flush()

    db.add_all(
        [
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
                phase_group=1,
            ),
        ]
    )
    if l1_state == "green":
        inter.active_light_id = l1.id
    elif l2_state == "green":
        inter.active_light_id = l2.id
    db.commit()
    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    return inter, l1, l2


def test_no_passage_without_approach_evidence(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-FAR", 30.0500, 31.2357, speed_kmh=50, heading=0, db=db
    )
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=l1.id,
        status="active",
        priority=1,
        started_at=models.utcnow(),
        activated_at=models.utcnow(),
        override_expires_at=models.utcnow() + timedelta(seconds=60),
        last_confirmed_at=models.utcnow(),
        min_distance_meters=400.0,
    )
    db.add(op)
    db.commit()

    amb.latitude = 30.0700
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(op)

    assert db.query(models.AmbulancePassage).count() == 0
    assert op.status == "active"


def test_entry_marks_entered_intersection_and_holds_green(db):
    _, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-ENTRY", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    amb.latitude = 30.0444
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    op = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.ambulance_id == amb.id)
        .one()
    )
    assert op.status == "entered_intersection"
    assert op.entered_intersection_at is not None
    assert db.query(models.AmbulancePassage).count() == 0
    db.refresh(l1)
    assert l1.current_state == "green"


def test_exit_after_entry_records_exactly_one_passage(db):
    _, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-EXIT", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    traffic_service.on_ambulance_moved(amb, db)
    amb.latitude = 30.0444
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    amb.latitude = 30.0500
    traffic_service.on_ambulance_moved(amb, db)
    amb.latitude = 30.0600
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    assert db.query(models.AmbulancePassage).count() == 1
    op = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.ambulance_id == amb.id)
        .one()
    )
    assert op.status == "completed"
    assert op.passed_at is not None


def test_max_duration_cap_expires_even_when_confirmed(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-CAP", 30.0444, 31.2357, speed_kmh=0, heading=0, db=db
    )
    now = models.utcnow()
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=l1.id,
        status="entered_intersection",
        priority=1,
        started_at=now - timedelta(seconds=220),
        activated_at=now - timedelta(seconds=200),
        entered_intersection_at=now - timedelta(seconds=200),
        override_expires_at=now + timedelta(hours=1),
        last_confirmed_at=now,
    )
    db.add(op)
    db.commit()

    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(op)
    assert op.status == "expired"
    assert op.end_reason == "max_duration_exceeded"


def test_entered_hold_then_expiry_when_signal_lost(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-HOLD", 30.0444, 31.2357, speed_kmh=0, heading=0, db=db
    )
    now = models.utcnow()
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=l1.id,
        status="entered_intersection",
        priority=1,
        started_at=now - timedelta(seconds=60),
        activated_at=now - timedelta(seconds=60),
        entered_intersection_at=now - timedelta(seconds=60),
        override_expires_at=now + timedelta(seconds=300),
        last_confirmed_at=now - timedelta(seconds=25),
    )
    db.add(op)
    db.commit()

    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(op)
    assert op.status == "expired"
    assert op.end_reason == "lost_after_entry"


def test_entered_within_hold_window_stays_green(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-HOLD2", 30.0444, 31.2357, speed_kmh=0, heading=0, db=db
    )
    now = models.utcnow()
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=l1.id,
        status="entered_intersection",
        priority=1,
        started_at=now - timedelta(seconds=30),
        activated_at=now - timedelta(seconds=30),
        entered_intersection_at=now - timedelta(seconds=30),
        override_expires_at=now - timedelta(seconds=1),
        last_confirmed_at=now - timedelta(seconds=5),
    )
    db.add(op)
    db.commit()

    traffic_service.tick_traffic_lights(db)
    db.commit()
    db.refresh(op)
    assert op.status == "entered_intersection"


def test_lost_before_entry_uses_grace_period(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-GRACE", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    amb.last_seen = models.utcnow() - timedelta(seconds=45)
    db.commit()
    traffic_service.tick_traffic_lights(db)
    db.commit()

    op = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.ambulance_id == amb.id)
        .one()
    )
    assert op.status == "expired"
    assert op.end_reason == "stale_detection"


def test_release_operation_does_not_fabricate_passage(db):
    _, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-REL", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    traffic_service.release_ambulance_operations(amb, "admin_status_update", db)
    db.commit()

    op = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.ambulance_id == amb.id)
        .one()
    )
    assert op.status == "cancelled"
    assert op.passed_at is None
    assert db.query(models.AmbulancePassage).count() == 0


def test_approach_without_registered_ambulance_is_noop(db):
    _, l1, l2 = _make_intersection(db)
    before = (l1.current_state, l2.current_state)

    action, events = traffic_service.handle_ambulance_approaching(
        ambulance_lat=30.0434,
        ambulance_lng=31.2357,
        speed_kmh=50,
        congestion="low",
        db=db,
        ambulance=None,
    )
    db.commit()

    assert action is None
    assert events == []
    db.refresh(l1)
    db.refresh(l2)
    assert (l1.current_state, l2.current_state) == before
    assert l1.is_emergency_override is False


def test_reapproach_cooldown_blocks_immediate_reopen(db):
    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-COOL", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    db.add(
        models.AmbulancePassage(
            ambulance_id=amb.id,
            traffic_light_id=l1.id,
            intersection_id=inter.id,
            passed_at=models.utcnow(),
            passage_method="geofence_entry_exit",
        )
    )
    db.commit()

    action, _ = traffic_service.on_ambulance_moved(amb, db)
    db.commit()

    assert action is not None
    assert action["mode"] == "passed_cooldown"
    assert (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.ambulance_id == amb.id,
            models.EmergencyOperation.status.in_(traffic_service.OPEN_OPERATION_STATUSES),
        )
        .count()
        == 0
    )


def test_operation_without_target_light_is_cancelled_not_completed(db):
    inter, _, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-ORPHAN", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    op = models.EmergencyOperation(
        ambulance_id=amb.id,
        intersection_id=inter.id,
        traffic_light_id=None,
        status="queued",
        priority=1,
        started_at=models.utcnow(),
        last_confirmed_at=models.utcnow(),
    )
    db.add(op)
    db.commit()

    traffic_service.on_ambulance_moved(amb, db)
    db.commit()
    db.refresh(op)
    assert op.status == "cancelled"
    assert op.end_reason == "missing_target_light"
    assert db.query(models.AmbulancePassage).count() == 0


def test_duplicate_open_operation_is_rejected_by_index(db):

    inter, l1, _ = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-DUP", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    db.commit()

    first = SessionLocal()
    second = SessionLocal()
    try:
        now = models.utcnow()
        first.add(
            models.EmergencyOperation(
                ambulance_id=amb.id,
                intersection_id=inter.id,
                traffic_light_id=l1.id,
                status="active",
                priority=1,
                started_at=now,
                activated_at=now,
                override_expires_at=now + timedelta(seconds=60),
                last_confirmed_at=now,
            )
        )
        first.commit()

        second.add(
            models.EmergencyOperation(
                ambulance_id=amb.id,
                intersection_id=inter.id,
                traffic_light_id=l1.id,
                status="active",
                priority=1,
                started_at=now,
                activated_at=now,
                override_expires_at=now + timedelta(seconds=60),
                last_confirmed_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            second.commit()
        second.rollback()
    finally:
        first.close()
        second.close()


def test_startup_restores_engaged_emergency_green(db):
    inter, l1, l2 = _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-RESTORE", 30.0444, 31.2357, speed_kmh=0, heading=0, db=db
    )
    now = models.utcnow()
    db.add(
        models.EmergencyOperation(
            ambulance_id=amb.id,
            intersection_id=inter.id,
            traffic_light_id=l1.id,
            status="active",
            priority=2,
            started_at=now,
            activated_at=now,
            override_expires_at=now + timedelta(minutes=5),
            last_confirmed_at=now,
        )
    )
    db.commit()

    traffic_service.reconcile_intersections_on_startup(db)
    db.commit()
    db.refresh(inter)
    db.refresh(l1)
    db.refresh(l2)
    assert inter.is_emergency_mode is True
    assert inter.phase_state == "emergency"
    assert inter.active_light_id == l1.id
    assert l1.current_state == "green"
    assert l1.is_emergency_override is True


def test_concurrent_updates_create_single_open_operation(db):
    _make_intersection(db)
    amb = traffic_service.register_ambulance(
        "AMB-CONC", 30.0434, 31.2357, speed_kmh=50, heading=0, db=db
    )
    db.commit()

    errors = []
    barrier = threading.Barrier(4)

    def worker():
        session = SessionLocal()
        try:
            barrier.wait(timeout=10)
            with traffic_service.traffic_critical_section():
                local_amb = (
                    session.query(models.Ambulance)
                    .filter(models.Ambulance.id == amb.id)
                    .one()
                )
                traffic_service.on_ambulance_moved(local_amb, session)
                session.commit()
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)
        finally:
            session.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    db.commit()
    assert errors == []
    open_count = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.ambulance_id == amb.id,
            models.EmergencyOperation.status.in_(traffic_service.OPEN_OPERATION_STATUSES),
        )
        .count()
    )
    assert open_count == 1
