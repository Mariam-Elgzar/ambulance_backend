from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models, schemas
from ..config import settings
from ..logging_config import logger
from ..realtime import ai_monitor

_SESSION_STARTED_AT = models.utcnow()

_CLASS_ALIAS_MAP = {
    "person": "persons",
    "persons": "persons",
    "pedestrian": "persons",
    "pedestrians": "persons",
    "car": "cars",
    "cars": "cars",
    "motorcycle": "motorcycles",
    "motorcycles": "motorcycles",
    "motorbike": "motorcycles",
    "bus": "buses",
    "buses": "buses",
    "truck": "trucks",
    "trucks": "trucks",
    "ambulance": "ambulances",
    "ambulances": "ambulances",
}


def _parse_optional_ref_id(raw: Optional[int | str]) -> Optional[int]:
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    m = re.search(r"(\d+)$", s)
    if m:
        return int(m.group(1))
    return None


def ensure_default_camera(db: Session, camera_id: str = "CAM-001") -> models.Camera:
    """
    Ensure the single physical camera (default CAM-001) exists in the DB.
    If no assignment is set yet and intersections/lights exist, assign it to the
    first intersection's first signal and record an active CameraAssignmentHistory row.
    """
    cam_key = camera_id.strip().upper()
    cam = db.query(models.Camera).filter(models.Camera.camera_id == cam_key).first()
    now = models.utcnow()

    if cam is None:
        first_link = (
            db.query(models.IntersectionLight)
            .order_by(models.IntersectionLight.intersection_id, models.IntersectionLight.phase_order)
            .first()
        )
        inter_id = first_link.intersection_id if first_link else None
        light_id = first_link.traffic_light_id if first_link else None
        light_obj = (
            db.query(models.TrafficLight).filter(models.TrafficLight.id == light_id).first()
            if light_id
            else None
        )
        cam = models.Camera(
            camera_id=cam_key,
            name="Primary Traffic Camera (CAM-001)" if cam_key == "CAM-001" else cam_key,
            location_name=light_obj.name if light_obj else None,
            latitude=light_obj.latitude if light_obj else None,
            longitude=light_obj.longitude if light_obj else None,
            intersection_id=inter_id,
            traffic_light_id=light_id,
            approach_heading=light_obj.approach_heading if light_obj else None,
            is_active=True,
            assignment_version=1,
            assigned_at=now if light_id else None,
        )
        db.add(cam)
        db.flush()

    active_hist = (
        db.query(models.CameraAssignmentHistory)
        .filter(
            models.CameraAssignmentHistory.camera_id == cam.camera_id,
            models.CameraAssignmentHistory.is_active.is_(True),
        )
        .first()
    )
    if active_hist is None and cam.traffic_light_id is not None:
        active_hist = models.CameraAssignmentHistory(
            camera_id=cam.camera_id,
            intersection_id=cam.intersection_id,
            traffic_light_id=cam.traffic_light_id,
            assignment_version=cam.assignment_version or 1,
            assigned_at=cam.assigned_at or now,
            is_active=True,
            notes="Initial active camera assignment",
        )
        db.add(active_hist)
        db.flush()

    return cam


def get_camera_assignment(
    camera_id: str, db: Session, now: Optional[datetime] = None
) -> schemas.CameraAssignmentOut:
    now = now or models.utcnow()
    cam = ensure_default_camera(db, camera_id)
    inter = (
        db.query(models.Intersection)
        .filter(models.Intersection.id == cam.intersection_id)
        .first()
        if cam.intersection_id
        else None
    )
    light = (
        db.query(models.TrafficLight)
        .filter(models.TrafficLight.id == cam.traffic_light_id)
        .first()
        if cam.traffic_light_id
        else None
    )
    ai_snap = ai_monitor.snapshot(now)
    return schemas.CameraAssignmentOut(
        camera_id=cam.camera_id,
        camera_name=cam.name,
        intersection_id=cam.intersection_id,
        intersection_name=inter.name if inter else None,
        traffic_light_id=cam.traffic_light_id,
        signal_name=light.name if light else None,
        assignment_version=cam.assignment_version or 1,
        assigned_at=cam.assigned_at,
        last_detection_at=cam.last_detection_at,
        last_seen_at=cam.last_seen_at,
        ai_status=ai_snap["status"],
    )


def assign_camera(
    camera_id: str,
    intersection_id: int,
    traffic_light_id: int,
    user_id: Optional[int],
    notes: Optional[str],
    db: Session,
    now: Optional[datetime] = None,
) -> tuple[schemas.CameraAssignmentOut, list[dict[str, Any]]]:
    now = now or models.utcnow()
    cam = ensure_default_camera(db, camera_id)

    inter = (
        db.query(models.Intersection)
        .filter(models.Intersection.id == intersection_id)
        .first()
    )
    if not inter:
        raise HTTPException(status_code=404, detail="Intersection not found")

    light = (
        db.query(models.TrafficLight)
        .filter(models.TrafficLight.id == traffic_light_id)
        .first()
    )
    if not light:
        raise HTTPException(status_code=404, detail="Traffic light not found")

    link = (
        db.query(models.IntersectionLight)
        .filter(
            models.IntersectionLight.intersection_id == intersection_id,
            models.IntersectionLight.traffic_light_id == traffic_light_id,
        )
        .first()
    )
    if not link:
        raise HTTPException(
            status_code=400,
            detail=f"Traffic light #{traffic_light_id} does not belong to intersection #{intersection_id}",
        )

    # Close previous active assignment history rows
    prev_rows = (
        db.query(models.CameraAssignmentHistory)
        .filter(
            models.CameraAssignmentHistory.camera_id == cam.camera_id,
            models.CameraAssignmentHistory.is_active.is_(True),
        )
        .all()
    )
    for row in prev_rows:
        row.is_active = False
        row.unassigned_at = now

    new_version = (cam.assignment_version or 0) + 1
    cam.intersection_id = intersection_id
    cam.traffic_light_id = traffic_light_id
    cam.location_name = light.name
    cam.latitude = light.latitude
    cam.longitude = light.longitude
    cam.approach_heading = light.approach_heading
    cam.assignment_version = new_version
    cam.assigned_at = now

    hist = models.CameraAssignmentHistory(
        camera_id=cam.camera_id,
        intersection_id=intersection_id,
        traffic_light_id=traffic_light_id,
        assignment_version=new_version,
        assigned_by_user_id=user_id,
        assigned_at=now,
        is_active=True,
        notes=notes,
    )
    db.add(hist)
    db.flush()

    out = get_camera_assignment(cam.camera_id, db, now=now)
    events = [
        {
            "type": "camera_assignment_changed",
            "camera_id": out.camera_id,
            "intersection_id": out.intersection_id,
            "intersection_name": out.intersection_name,
            "traffic_light_id": out.traffic_light_id,
            "signal_name": out.signal_name,
            "assignment_version": out.assignment_version,
            "assigned_at": now.isoformat(),
        }
    ]
    return out, events


def _aggregate_detections(
    detections: list[schemas.TrafficDetectionItemIn],
) -> tuple[dict[str, int], list[tuple[str, str]]]:
    counts: dict[str, int] = {
        "persons": 0,
        "cars": 0,
        "motorcycles": 0,
        "buses": 0,
        "trucks": 0,
        "ambulances": 0,
    }
    track_pairs: list[tuple[str, str]] = []
    seen_tracks: set[tuple[str, str]] = set()
    for item in detections:
        canonical = _CLASS_ALIAS_MAP.get(item.object_class.strip().lower())
        if not canonical:
            continue
        if item.track_id:
            tid = item.track_id.strip()
            key = (canonical, tid)
            if key in seen_tracks:
                continue
            seen_tracks.add(key)
            track_pairs.append(key)
        counts[canonical] += 1
    return counts, track_pairs


def _find_session_by_ref(
    session_ref: int | str, db: Session
) -> Optional[models.MonitoringSession]:
    if isinstance(session_ref, int) or str(session_ref).strip().isdigit():
        return (
            db.query(models.MonitoringSession)
            .filter(models.MonitoringSession.id == int(session_ref))
            .first()
        )
    return (
        db.query(models.MonitoringSession)
        .filter(models.MonitoringSession.session_uid == str(session_ref).strip())
        .first()
    )


def start_monitoring_session(
    camera_id: str,
    source_type: str = "live",
    source_name: Optional[str] = None,
    traffic_light_id: Optional[int] = None,
    force_new: bool = False,
    db: Session = None,  # type: ignore[assignment]
) -> tuple[models.MonitoringSession, list[dict[str, Any]]]:
    now = models.utcnow()
    cam = ensure_default_camera(db, camera_id)
    target_light_id = traffic_light_id if traffic_light_id is not None else cam.traffic_light_id
    target_inter_id = cam.intersection_id
    if traffic_light_id is not None:
        lk = (
            db.query(models.IntersectionLight)
            .filter(models.IntersectionLight.traffic_light_id == traffic_light_id)
            .first()
        )
        if lk:
            target_inter_id = lk.intersection_id

    # Live streaming reconnection: reuse active live session unless force_new=True
    if source_type == "live" and not force_new:
        existing_live = (
            db.query(models.MonitoringSession)
            .filter(
                models.MonitoringSession.camera_id == cam.camera_id,
                models.MonitoringSession.source_type == "live",
                models.MonitoringSession.status == "active",
                models.MonitoringSession.traffic_light_id == target_light_id,
            )
            .order_by(models.MonitoringSession.started_at.desc())
            .first()
        )
        if existing_live:
            existing_live.last_activity_at = now
            db.flush()
            return existing_live, []

    # Close any prior active session on this camera
    prior_active = (
        db.query(models.MonitoringSession)
        .filter(
            models.MonitoringSession.camera_id == cam.camera_id,
            models.MonitoringSession.status == "active",
        )
        .all()
    )
    events: list[dict[str, Any]] = []
    for old_sess in prior_active:
        old_sess.status = "completed"
        old_sess.ended_at = now
        events.append(
            {
                "type": "monitoring_session_completed",
                "session_id": old_sess.id,
                "session_uid": old_sess.session_uid,
                "camera_id": old_sess.camera_id,
                "traffic_light_id": old_sess.traffic_light_id,
                "source_type": old_sess.source_type,
                "ended_at": now.isoformat(),
            }
        )

    uid = f"SES-{now.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
    sess = models.MonitoringSession(
        session_uid=uid,
        camera_id=cam.camera_id,
        intersection_id=target_inter_id,
        traffic_light_id=target_light_id,
        source_type=source_type,
        source_name=source_name,
        status="active",
        frame_count=0,
        started_at=now,
        last_activity_at=now,
    )
    db.add(sess)
    db.flush()
    events.append(
        {
            "type": "monitoring_session_started",
            "session_id": sess.id,
            "session_uid": sess.session_uid,
            "camera_id": sess.camera_id,
            "intersection_id": sess.intersection_id,
            "traffic_light_id": sess.traffic_light_id,
            "source_type": sess.source_type,
            "source_name": sess.source_name,
            "started_at": sess.started_at.isoformat(),
        }
    )
    return sess, events


def stop_monitoring_session(
    session_ref: int | str,
    db: Session,
) -> tuple[models.MonitoringSession, list[dict[str, Any]]]:
    sess = _find_session_by_ref(session_ref, db)
    if not sess:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    now = models.utcnow()
    if sess.status == "active":
        sess.status = "completed"
        sess.ended_at = now
        sess.last_activity_at = now
        db.flush()
    events = [
        {
            "type": "monitoring_session_completed",
            "session_id": sess.id,
            "session_uid": sess.session_uid,
            "camera_id": sess.camera_id,
            "traffic_light_id": sess.traffic_light_id,
            "source_type": sess.source_type,
            "ended_at": (sess.ended_at or now).isoformat(),
        }
    ]
    return sess, events


def resolve_session_for_camera(
    camera_id: str,
    explicit_session_id: Optional[int | str],
    source_type: Optional[str],
    db: Session,
) -> tuple[models.MonitoringSession, list[dict[str, Any]]]:
    now = models.utcnow()
    if explicit_session_id is not None:
        sess = _find_session_by_ref(explicit_session_id, db)
        if not sess:
            raise HTTPException(status_code=404, detail="Monitoring session not found")
        sess.last_activity_at = now
        db.flush()
        return sess, []

    cam = ensure_default_camera(db, camera_id)
    active = (
        db.query(models.MonitoringSession)
        .filter(
            models.MonitoringSession.camera_id == cam.camera_id,
            models.MonitoringSession.status == "active",
        )
        .order_by(models.MonitoringSession.started_at.desc())
        .first()
    )
    if active:
        active.last_activity_at = now
        db.flush()
        return active, []

    return start_monitoring_session(
        camera_id=cam.camera_id,
        source_type=source_type or "live",
        db=db,
    )


def process_traffic_stats(
    payload: schemas.AITrafficStatsIn,
    db: Session,
) -> tuple[schemas.AITrafficStatsOut, list[dict[str, Any]]]:
    now = models.utcnow()
    events_to_publish: list[dict[str, Any]] = []

    ai_transition = ai_monitor.record_activity(now, kind="detection")
    if ai_transition == "online":
        events_to_publish.append(
            {
                "type": "ai_connection_status",
                "status": "online",
                "last_seen_at": now.isoformat(),
                "last_detection_at": now.isoformat(),
            }
        )

    cam = ensure_default_camera(db, payload.camera_id)
    cam.last_seen_at = now

    event_ts = payload.timestamp or now
    age_seconds = (now - event_ts).total_seconds()
    if age_seconds > settings.MAX_EVENT_AGE_SECONDS:
        return (
            schemas.AITrafficStatsOut(
                status="stale_ignored",
                camera_id=cam.camera_id,
                intersection_id=cam.intersection_id,
                traffic_light_id=cam.traffic_light_id,
                assignment_version=cam.assignment_version,
                source=payload.source,
                counting_mode=payload.counting_mode,
                counts=schemas.TrafficClassCountsOut(),
                message=f"Traffic stats timestamp is too old ({int(age_seconds)}s)",
            ),
            events_to_publish,
        )

    # Guard against delayed events from a previous camera assignment
    if (
        payload.assignment_version is not None
        and payload.assignment_version != cam.assignment_version
    ):
        logger.info(
            "Ignoring stale-assignment traffic stats for %s (event_v=%s active_v=%s)",
            cam.camera_id,
            payload.assignment_version,
            cam.assignment_version,
        )
        return (
            schemas.AITrafficStatsOut(
                status="stale_assignment_ignored",
                camera_id=cam.camera_id,
                intersection_id=cam.intersection_id,
                traffic_light_id=cam.traffic_light_id,
                assignment_version=cam.assignment_version,
                source=payload.source,
                counting_mode=payload.counting_mode,
                counts=schemas.TrafficClassCountsOut(),
                message="Event assignment_version does not match active camera assignment",
            ),
            events_to_publish,
        )

    req_inter_id = _parse_optional_ref_id(payload.intersection_id)
    req_signal_id = _parse_optional_ref_id(payload.signal_id)
    if (
        req_signal_id is not None
        and cam.traffic_light_id is not None
        and req_signal_id != cam.traffic_light_id
    ) or (
        req_inter_id is not None
        and cam.intersection_id is not None
        and req_inter_id != cam.intersection_id
    ):
        return (
            schemas.AITrafficStatsOut(
                status="stale_assignment_ignored",
                camera_id=cam.camera_id,
                intersection_id=cam.intersection_id,
                traffic_light_id=cam.traffic_light_id,
                assignment_version=cam.assignment_version,
                source=payload.source,
                counting_mode=payload.counting_mode,
                counts=schemas.TrafficClassCountsOut(),
                message="Event target intersection/signal does not match active camera assignment",
            ),
            events_to_publish,
        )

    if payload.counts is None and payload.detections is None:
        raise HTTPException(
            status_code=422,
            detail="Either counts or detections must be provided",
        )

    track_pairs: list[tuple[str, str]] = []
    if payload.counts is not None:
        counts_out = schemas.TrafficClassCountsOut(
            persons=payload.counts.persons,
            cars=payload.counts.cars,
            motorcycles=payload.counts.motorcycles,
            buses=payload.counts.buses,
            trucks=payload.counts.trucks,
            ambulances=payload.counts.ambulances,
        )
    else:
        agg, track_pairs = _aggregate_detections(payload.detections or [])
        counts_out = schemas.TrafficClassCountsOut(**agg)

    sess, sess_events = resolve_session_for_camera(
        cam.camera_id,
        payload.session_id,
        payload.source_type,
        db,
    )
    events_to_publish.extend(sess_events)
    track_ids = [t for _, t in track_pairs]

    # Record unique tracked objects per session so repeated frames do not inflate cumulative counts
    for cls_name, tid in track_pairs:
        try:
            with db.begin_nested():
                db.add(
                    models.SessionTrackedObject(
                        session_id=sess.id,
                        object_class=cls_name,
                        track_id=tid,
                        first_seen_at=event_ts,
                    )
                )
                db.flush()
        except IntegrityError:
            pass

    active_hist = (
        db.query(models.CameraAssignmentHistory)
        .filter(
            models.CameraAssignmentHistory.camera_id == cam.camera_id,
            models.CameraAssignmentHistory.is_active.is_(True),
        )
        .order_by(models.CameraAssignmentHistory.id.desc())
        .first()
    )

    # Deduplication by (camera_id, event_id) or identical (camera_id, assignment_id, event_timestamp)
    if payload.event_id:
        existing_ev = (
            db.query(models.TrafficStatisticsEvent)
            .filter(
                models.TrafficStatisticsEvent.camera_id == cam.camera_id,
                models.TrafficStatisticsEvent.event_id == payload.event_id,
            )
            .first()
        )
        if existing_ev:
            return (
                schemas.AITrafficStatsOut(
                    status="deduplicated",
                    stat_event_id=existing_ev.id,
                    deduplicated=True,
                    camera_id=cam.camera_id,
                    intersection_id=existing_ev.intersection_id,
                    traffic_light_id=existing_ev.traffic_light_id,
                    assignment_version=existing_ev.assignment_version,
                    source=existing_ev.source,
                    counting_mode=existing_ev.counting_mode,
                    counts=counts_out,
                    message="Duplicate event_id ignored",
                ),
                events_to_publish,
            )
    elif payload.timestamp is not None:
        same_ts = (
            db.query(models.TrafficStatisticsEvent)
            .filter(
                models.TrafficStatisticsEvent.camera_id == cam.camera_id,
                models.TrafficStatisticsEvent.traffic_light_id == cam.traffic_light_id,
                models.TrafficStatisticsEvent.event_timestamp == event_ts,
            )
            .first()
        )
        if same_ts:
            return (
                schemas.AITrafficStatsOut(
                    status="deduplicated",
                    stat_event_id=same_ts.id,
                    deduplicated=True,
                    camera_id=cam.camera_id,
                    intersection_id=same_ts.intersection_id,
                    traffic_light_id=same_ts.traffic_light_id,
                    assignment_version=same_ts.assignment_version,
                    source=same_ts.source,
                    counting_mode=same_ts.counting_mode,
                    counts=counts_out,
                    message="Duplicate timestamp event ignored",
                ),
                events_to_publish,
            )

    row = models.TrafficStatisticsEvent(
        session_id=sess.id,
        camera_id=cam.camera_id,
        intersection_id=cam.intersection_id,
        traffic_light_id=cam.traffic_light_id,
        assignment_id=active_hist.id if active_hist else None,
        assignment_version=cam.assignment_version,
        event_id=payload.event_id,
        source=payload.source,
        source_type=sess.source_type,
        is_simulated=(payload.source == "simulated"),
        counting_mode=payload.counting_mode,
        event_timestamp=event_ts,
        received_at=now,
        persons_count=counts_out.persons,
        cars_count=counts_out.cars,
        motorcycles_count=counts_out.motorcycles,
        buses_count=counts_out.buses,
        trucks_count=counts_out.trucks,
        ambulances_count=counts_out.ambulances,
        tracking_ids_json=json.dumps(track_ids) if track_ids else None,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        existing_ev = (
            db.query(models.TrafficStatisticsEvent)
            .filter(
                models.TrafficStatisticsEvent.camera_id == cam.camera_id,
                models.TrafficStatisticsEvent.event_id == payload.event_id,
            )
            .first()
        )
        return (
            schemas.AITrafficStatsOut(
                status="deduplicated",
                stat_event_id=existing_ev.id if existing_ev else None,
                deduplicated=True,
                camera_id=cam.camera_id,
                intersection_id=cam.intersection_id,
                traffic_light_id=cam.traffic_light_id,
                assignment_version=cam.assignment_version,
                source=payload.source,
                counting_mode=payload.counting_mode,
                counts=counts_out,
                message="Duplicate event_id ignored",
            ),
            events_to_publish,
        )

    cam.last_detection_at = event_ts
    db.flush()

    summary = build_traffic_stats_summary(
        db,
        traffic_light_id=cam.traffic_light_id,
        intersection_id=cam.intersection_id,
        camera_id=cam.camera_id,
        period="today",
        session_id=sess.id,
    )

    events_to_publish.append(
        {
            "type": "traffic_statistics_updated",
            "stat_event_id": row.id,
            "session_id": sess.id,
            "session_uid": sess.session_uid,
            "source_type": sess.source_type,
            "camera_id": cam.camera_id,
            "intersection_id": cam.intersection_id,
            "traffic_light_id": cam.traffic_light_id,
            "assignment_version": cam.assignment_version,
            "source": payload.source,
            "is_simulated": (payload.source == "simulated"),
            "counting_mode": payload.counting_mode,
            "event_timestamp": event_ts.isoformat(),
            "live_counts": counts_out.model_dump(),
            "cumulative_counts": summary.cumulative_counts.model_dump(),
            "confirmed_ambulance_passages": summary.confirmed_ambulance_passages,
        }
    )

    return (
        schemas.AITrafficStatsOut(
            status="success",
            stat_event_id=row.id,
            session_id=sess.session_uid,
            deduplicated=False,
            camera_id=cam.camera_id,
            intersection_id=cam.intersection_id,
            traffic_light_id=cam.traffic_light_id,
            assignment_version=cam.assignment_version,
            source=payload.source,
            source_type=sess.source_type,
            counting_mode=payload.counting_mode,
            counts=counts_out,
            message="Traffic statistics recorded",
        ),
        events_to_publish,
    )


def _period_cutoff(period: str, now: datetime) -> Optional[datetime]:
    if period == "last_hour":
        return now - timedelta(hours=1)
    if period == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "session":
        return _SESSION_STARTED_AT
    return None


def build_traffic_stats_summary(
    db: Session,
    traffic_light_id: Optional[int] = None,
    intersection_id: Optional[int] = None,
    camera_id: str = "CAM-001",
    period: str = "today",
    source_filter: str = "all",
    session_id: Optional[int | str] = None,
) -> schemas.TrafficStatsSummaryOut:
    now = models.utcnow()
    cam_assignment = get_camera_assignment(camera_id, db, now=now)

    target_light_id = (
        traffic_light_id
        if traffic_light_id is not None
        else cam_assignment.traffic_light_id
    )
    target_inter_id = (
        intersection_id
        if intersection_id is not None
        else cam_assignment.intersection_id
    )

    sess_q = db.query(models.MonitoringSession)
    if target_light_id is not None:
        sess_q = sess_q.filter(models.MonitoringSession.traffic_light_id == target_light_id)
    elif target_inter_id is not None:
        sess_q = sess_q.filter(models.MonitoringSession.intersection_id == target_inter_id)
    sessions_list = (
        sess_q.order_by(models.MonitoringSession.started_at.desc()).limit(25).all()
    )
    active_session = next((s for s in sessions_list if s.status == "active"), None)

    selected_session_obj: Optional[models.MonitoringSession] = None
    explicit_all_sessions = str(session_id).lower() == "all" if session_id is not None else False
    if session_id is not None and not explicit_all_sessions:
        selected_session_obj = _find_session_by_ref(session_id, db)
    elif not explicit_all_sessions:
        selected_session_obj = active_session

    q = db.query(models.TrafficStatisticsEvent)
    if target_light_id is not None:
        q = q.filter(models.TrafficStatisticsEvent.traffic_light_id == target_light_id)
    elif target_inter_id is not None:
        q = q.filter(models.TrafficStatisticsEvent.intersection_id == target_inter_id)

    if not explicit_all_sessions:
        if selected_session_obj is not None:
            q = q.filter(models.TrafficStatisticsEvent.session_id == selected_session_obj.id)
        elif sessions_list:
            # All sessions for this signal are completed -> active session has no mixed stats!
            q = q.filter(models.TrafficStatisticsEvent.id == -1)

    if source_filter in ("ai", "simulated"):
        q = q.filter(models.TrafficStatisticsEvent.source == source_filter)

    latest = q.order_by(models.TrafficStatisticsEvent.event_timestamp.desc(), models.TrafficStatisticsEvent.id.desc()).first()
    live_counts = (
        schemas.TrafficClassCountsOut(
            persons=latest.persons_count,
            cars=latest.cars_count,
            motorcycles=latest.motorcycles_count,
            buses=latest.buses_count,
            trucks=latest.trucks_count,
            ambulances=latest.ambulances_count,
        )
        if latest
        else schemas.TrafficClassCountsOut()
    )

    cutoff = _period_cutoff(period, now)
    cq = q
    if cutoff is not None:
        cq = cq.filter(models.TrafficStatisticsEvent.event_timestamp >= cutoff)

    # Use unique SessionTrackedObject counts when track_ids were recorded for the selected session
    tracked_counts: dict[str, int] = {}
    if selected_session_obj is not None:
        t_rows = (
            db.query(
                models.SessionTrackedObject.object_class,
                func.count(models.SessionTrackedObject.id),
            )
            .filter(models.SessionTrackedObject.session_id == selected_session_obj.id)
            .group_by(models.SessionTrackedObject.object_class)
            .all()
        )
        tracked_counts = {cls_name: int(cnt) for cls_name, cnt in t_rows}

    if tracked_counts:
        # Sum any pre-aggregated (non-track-id) events + unique SessionTrackedObject counts
        untracked_q = cq.filter(models.TrafficStatisticsEvent.tracking_ids_json.is_(None))
        u_sums = untracked_q.with_entities(
            func.sum(models.TrafficStatisticsEvent.persons_count),
            func.sum(models.TrafficStatisticsEvent.cars_count),
            func.sum(models.TrafficStatisticsEvent.motorcycles_count),
            func.sum(models.TrafficStatisticsEvent.buses_count),
            func.sum(models.TrafficStatisticsEvent.trucks_count),
            func.sum(models.TrafficStatisticsEvent.ambulances_count),
        ).first()

        def _combine(idx: int, cls_key: str) -> Optional[int]:
            u_val = int(u_sums[idx]) if u_sums and u_sums[idx] is not None else 0
            t_val = tracked_counts.get(cls_key, 0)
            total = u_val + t_val
            if total > 0:
                return total
            if latest and getattr(latest, f"{cls_key}_count") is not None:
                return 0
            return None

        cumulative_counts = schemas.TrafficClassCountsOut(
            persons=_combine(0, "persons"),
            cars=_combine(1, "cars"),
            motorcycles=_combine(2, "motorcycles"),
            buses=_combine(3, "buses"),
            trucks=_combine(4, "trucks"),
            ambulances=_combine(5, "ambulances"),
        )
    else:
        sums = cq.with_entities(
            func.sum(models.TrafficStatisticsEvent.persons_count),
            func.sum(models.TrafficStatisticsEvent.cars_count),
            func.sum(models.TrafficStatisticsEvent.motorcycles_count),
            func.sum(models.TrafficStatisticsEvent.buses_count),
            func.sum(models.TrafficStatisticsEvent.trucks_count),
            func.sum(models.TrafficStatisticsEvent.ambulances_count),
        ).first()

        cumulative_counts = schemas.TrafficClassCountsOut(
            persons=int(sums[0]) if sums and sums[0] is not None else None,
            cars=int(sums[1]) if sums and sums[1] is not None else None,
            motorcycles=int(sums[2]) if sums and sums[2] is not None else None,
            buses=int(sums[3]) if sums and sums[3] is not None else None,
            trucks=int(sums[4]) if sums and sums[4] is not None else None,
            ambulances=int(sums[5]) if sums and sums[5] is not None else None,
        )

    passage_q = db.query(func.count(models.AmbulancePassage.id))
    if target_light_id is not None:
        passage_q = passage_q.filter(models.AmbulancePassage.traffic_light_id == target_light_id)
    elif target_inter_id is not None:
        passage_q = passage_q.filter(models.AmbulancePassage.intersection_id == target_inter_id)
    if cutoff is not None:
        passage_q = passage_q.filter(models.AmbulancePassage.passed_at >= cutoff)
    confirmed_passages = int(passage_q.scalar() or 0)

    # Count unique detected / associated ambulances for this signal from actual DB records
    # (EmergencyOperation + AmbulanceEvent), separate from confirmed passages.
    from .traffic_service import OPEN_OPERATION_STATUSES

    detected_amb_ids: set[int] = set()
    active_emg_count = 0
    if target_light_id is not None:
        op_q = db.query(models.EmergencyOperation).filter(
            models.EmergencyOperation.traffic_light_id == target_light_id
        )
        ev_q = db.query(models.AmbulanceEvent).filter(
            models.AmbulanceEvent.traffic_light_id == target_light_id
        )
    elif target_inter_id is not None:
        op_q = db.query(models.EmergencyOperation).filter(
            models.EmergencyOperation.intersection_id == target_inter_id
        )
        ev_q = db.query(models.AmbulanceEvent).filter(models.AmbulanceEvent.id == -1)
    else:
        op_q = db.query(models.EmergencyOperation).filter(models.EmergencyOperation.id == -1)
        ev_q = db.query(models.AmbulanceEvent).filter(models.AmbulanceEvent.id == -1)

    if cutoff is not None:
        op_q = op_q.filter(models.EmergencyOperation.started_at >= cutoff)
        ev_q = ev_q.filter(models.AmbulanceEvent.timestamp >= cutoff)

    for op_row in op_q.all():
        detected_amb_ids.add(op_row.ambulance_id)
        if op_row.status in OPEN_OPERATION_STATUSES:
            active_emg_count += 1
    for ev_row in ev_q.all():
        if ev_row.ambulance_id:
            detected_amb_ids.add(ev_row.ambulance_id)

    detected_ambulances_count = len(detected_amb_ids)
    if live_counts.ambulances is None and detected_ambulances_count > 0:
        live_counts.ambulances = active_emg_count if active_emg_count > 0 else detected_ambulances_count
    if (cumulative_counts.ambulances is None or cumulative_counts.ambulances == 0) and detected_ambulances_count > 0:
        cumulative_counts.ambulances = detected_ambulances_count

    recent_rows = (
        cq.order_by(
            models.TrafficStatisticsEvent.event_timestamp.desc(),
            models.TrafficStatisticsEvent.id.desc(),
        )
        .limit(15)
        .all()
    )
    recent_events = [
        schemas.TrafficStatRecentEventOut(
            id=r.id,
            session_id=r.session_id,
            camera_id=r.camera_id,
            intersection_id=r.intersection_id,
            traffic_light_id=r.traffic_light_id,
            source=r.source,
            source_type=r.source_type,
            is_simulated=r.is_simulated,
            counting_mode=r.counting_mode,
            event_timestamp=r.event_timestamp,
            persons=r.persons_count,
            cars=r.cars_count,
            motorcycles=r.motorcycles_count,
            buses=r.buses_count,
            trucks=r.trucks_count,
            ambulances=r.ambulances_count,
        )
        for r in recent_rows
    ]

    return schemas.TrafficStatsSummaryOut(
        camera_assignment=cam_assignment,
        active_session=schemas.MonitoringSessionOut.model_validate(active_session) if active_session else None,
        selected_session_id=selected_session_obj.id if selected_session_obj else None,
        sessions=[schemas.MonitoringSessionOut.model_validate(s) for s in sessions_list],
        intersection_id=target_inter_id,
        traffic_light_id=target_light_id,
        period=period,
        source_filter=source_filter,
        counting_mode=latest.counting_mode if latest else "frame_detection",
        live_counts=live_counts,
        cumulative_counts=cumulative_counts,
        confirmed_ambulance_passages=confirmed_passages,
        detected_ambulances_count=detected_ambulances_count,
        active_emergency_count=active_emg_count,
        last_updated_at=latest.event_timestamp if latest else None,
        recent_events=recent_events,
    )


def _camera_info_for_signal(
    light_id: int, db: Session, now: datetime
) -> schemas.SignalCameraInfoOut:
    from ..realtime import camera_frame_hub

    cam = (
        db.query(models.Camera)
        .filter(
            models.Camera.traffic_light_id == light_id,
            models.Camera.is_active.is_(True),
        )
        .first()
    )
    if cam is None:
        return schemas.SignalCameraInfoOut(
            camera_id=None,
            is_assigned=False,
            stream_status="no_camera",
            stream_url=None,
        )

    frame_state = camera_frame_hub.get_status(cam.camera_id, now=now)
    return schemas.SignalCameraInfoOut(
        camera_id=cam.camera_id,
        camera_name=cam.name,
        is_assigned=True,
        assignment_version=cam.assignment_version,
        assigned_at=cam.assigned_at,
        last_detection_at=cam.last_detection_at,
        stream_status=frame_state["status"],
        last_frame_at=frame_state["last_frame_at"],
        seconds_since_last_frame=frame_state["seconds_since_last_frame"],
        frame_seq=frame_state["frame_seq"],
        stream_url=f"/traffic/cameras/{cam.camera_id}/stream",
    )


def build_signal_list(db: Session) -> list[schemas.SignalListItemOut]:
    from ..realtime import camera_frame_hub
    from .traffic_service import compute_light_timing

    now = models.utcnow()
    ensure_default_camera(db, "CAM-001")

    lights = db.query(models.TrafficLight).order_by(models.TrafficLight.id).all()
    intersections = {i.id: i for i in db.query(models.Intersection).all()}
    links = db.query(models.IntersectionLight).all()
    crossings = {
        c.intersection_id: c for c in db.query(models.PedestrianCrossing).all()
    }
    cameras_by_light = {
        c.traffic_light_id: c
        for c in db.query(models.Camera).filter(models.Camera.is_active.is_(True)).all()
        if c.traffic_light_id is not None
    }
    passage_counts = {
        lid: int(cnt)
        for lid, cnt in db.query(
            models.AmbulancePassage.traffic_light_id,
            func.count(models.AmbulancePassage.id),
        )
        .group_by(models.AmbulancePassage.traffic_light_id)
        .all()
    }

    light_to_link = {lk.traffic_light_id: lk for lk in links}
    lights_by_id = {l.id: l for l in lights}
    inter_lights_map: dict[int, list[models.TrafficLight]] = {}
    inter_links_map: dict[int, dict[int, models.IntersectionLight]] = {}
    for lk in sorted(links, key=lambda x: (x.phase_order, x.traffic_light_id)):
        if lk.traffic_light_id in lights_by_id:
            inter_lights_map.setdefault(lk.intersection_id, []).append(
                lights_by_id[lk.traffic_light_id]
            )
            inter_links_map.setdefault(lk.intersection_id, {})[lk.traffic_light_id] = lk

    items: list[schemas.SignalListItemOut] = []
    for l in lights:
        lk = light_to_link.get(l.id)
        inter_id = lk.intersection_id if lk else None
        inter = intersections.get(inter_id) if inter_id else None
        members = inter_lights_map.get(inter_id, [l]) if inter_id else [l]
        links_map = inter_links_map.get(inter_id, {}) if inter_id else {}
        crossing = crossings.get(inter_id) if inter_id else None
        timing = compute_light_timing(l, inter, members, links_map, crossing, now)
        cam = cameras_by_light.get(l.id)
        cam_status = (
            camera_frame_hub.get_status(cam.camera_id, now=now)["status"]
            if cam
            else "no_camera"
        )
        inter_name = inter.name if inter else "Unassigned Intersection"
        items.append(
            schemas.SignalListItemOut(
                id=l.id,
                name=l.name,
                intersection_id=inter_id,
                intersection_name=inter.name if inter else None,
                label=f"{inter_name} — {l.name}",
                state=l.current_state,
                control_mode=timing["control_mode"],
                remaining_seconds=timing["remaining_seconds"],
                is_emergency=l.is_emergency_override,
                passage_count=passage_counts.get(l.id, 0),
                assigned_camera_id=cam.camera_id if cam else None,
                camera_stream_status=cam_status,
            )
        )
    return items


def build_signal_dashboard(
    signal_id: int,
    db: Session,
    period: str = "today",
    source_filter: str = "all",
    session_id: Optional[int | str] = None,
) -> schemas.SignalDashboardOut:
    from .traffic_service import (
        OPEN_OPERATION_STATUSES,
        compute_light_timing,
        haversine_meters,
    )

    now = models.utcnow()
    light = (
        db.query(models.TrafficLight)
        .filter(models.TrafficLight.id == signal_id)
        .first()
    )
    if not light:
        raise HTTPException(status_code=404, detail="Traffic signal not found")

    lk = (
        db.query(models.IntersectionLight)
        .filter(models.IntersectionLight.traffic_light_id == light.id)
        .first()
    )
    inter_id = lk.intersection_id if lk else None
    inter = (
        db.query(models.Intersection).filter(models.Intersection.id == inter_id).first()
        if inter_id
        else None
    )
    links_rows = (
        db.query(models.IntersectionLight)
        .filter(models.IntersectionLight.intersection_id == inter_id)
        .order_by(models.IntersectionLight.phase_order)
        .all()
        if inter_id
        else []
    )
    member_ids = [r.traffic_light_id for r in links_rows]
    members = (
        db.query(models.TrafficLight).filter(models.TrafficLight.id.in_(member_ids)).all()
        if member_ids
        else [light]
    )
    links_map = {r.traffic_light_id: r for r in links_rows}
    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == inter_id)
        .first()
        if inter_id
        else None
    )
    timing = compute_light_timing(light, inter, members, links_map, crossing, now)

    recent_passages_rows = (
        db.query(models.AmbulancePassage)
        .filter(models.AmbulancePassage.traffic_light_id == light.id)
        .order_by(models.AmbulancePassage.passed_at.desc())
        .limit(20)
        .all()
    )
    total_passages = (
        db.query(func.count(models.AmbulancePassage.id))
        .filter(models.AmbulancePassage.traffic_light_id == light.id)
        .scalar()
        or 0
    )

    # Determine accurate Phase / Mode label from controller & recent operation state
    phase_mode_label = timing["phase_mode_label"]
    if inter is not None and inter.phase_state in ("yellow_clearance", "all_red"):
        recent_passed_op = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.traffic_light_id == light.id,
                models.EmergencyOperation.status == "completed",
                models.EmergencyOperation.end_reason == "passed",
                models.EmergencyOperation.ended_at >= now - timedelta(seconds=15),
            )
            .first()
        )
        recent_ended_op = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.intersection_id == inter.id,
                models.EmergencyOperation.status.in_(("completed", "expired", "cancelled")),
                models.EmergencyOperation.ended_at >= now - timedelta(seconds=15),
            )
            .first()
        )
        if recent_passed_op is not None:
            phase_mode_label = "Emergency Passage Confirmed"
        elif recent_ended_op is not None:
            phase_mode_label = "Returning to Normal Cycle"
    elif (
        not light.is_emergency_override
        and inter is not None
        and inter.phase_state == "normal"
        and recent_passages_rows
        and (now - recent_passages_rows[0].passed_at).total_seconds() <= 8
    ):
        phase_mode_label = "Emergency Passage Confirmed"

    map_light = schemas.MapLightOut(
        id=light.id,
        osm_node_id=light.osm_node_id,
        name=light.name,
        lat=light.latitude,
        lng=light.longitude,
        approach_heading=light.approach_heading,
        direction_label=light.direction_label or (lk.direction_label if lk else None),
        intersection_id=inter_id,
        phase_group=lk.phase_group if lk else 0,
        state=light.current_state,
        green_seconds=light.current_green_seconds,
        phase_started_at=timing["phase_started_at"],
        phase_ends_at=timing["phase_ends_at"],
        remaining_seconds=timing["remaining_seconds"],
        next_state=timing["next_state"],
        next_phase_duration_seconds=timing["next_phase_duration_seconds"],
        control_mode=timing["control_mode"],
        phase_mode_label=phase_mode_label,
        congestion=light.congestion_level,
        is_emergency=light.is_emergency_override,
        is_pedestrian_priority=light.pedestrian_override,
        controlled_by_ambulance_id=light.controlled_by_ambulance_id,
        override_expires_at=light.override_expires_at,
        passage_count=int(total_passages),
        recent_passages=[
            schemas.AmbulancePassageOut.model_validate(p) for p in recent_passages_rows[:5]
        ],
        updated_at=light.updated_at,
    )

    cam_info = _camera_info_for_signal(light.id, db, now)
    cam_for_stats = cam_info.camera_id or "CAM-001"
    stats_summary = build_traffic_stats_summary(
        db,
        traffic_light_id=light.id,
        intersection_id=inter_id,
        camera_id=cam_for_stats,
        period=period,
        source_filter=source_filter,
        session_id=session_id,
    )
    if not cam_info.is_assigned:
        stats_summary.camera_assignment = None

    # Signal-specific ambulance activity (strictly associated with this signal)
    ops_rows = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.traffic_light_id == light.id)
        .order_by(models.EmergencyOperation.started_at.desc())
        .limit(15)
        .all()
    )
    seen_amb_ids: set[int] = set()
    ambulance_activities: list[schemas.SignalAmbulanceActivityOut] = []
    for op in ops_rows:
        if op.ambulance_id in seen_amb_ids:
            continue
        amb = (
            db.query(models.Ambulance)
            .filter(models.Ambulance.id == op.ambulance_id)
            .first()
        )
        if not amb:
            continue
        seen_amb_ids.add(amb.id)
        last_ev = (
            db.query(models.AmbulanceEvent)
            .filter(models.AmbulanceEvent.ambulance_id == amb.id)
            .order_by(models.AmbulanceEvent.timestamp.desc())
            .first()
        )
        dist = haversine_meters(amb.latitude, amb.longitude, light.latitude, light.longitude)
        if op.status == "completed" and op.passed_at:
            em_stage = "passed"
        elif op.status == "entered_intersection":
            em_stage = "crossing"
        elif op.status in ("active", "clearing"):
            em_stage = "approaching"
        elif op.status in ("queued", "pending"):
            em_stage = "queued"
        else:
            em_stage = op.status

        ambulance_activities.append(
            schemas.SignalAmbulanceActivityOut(
                ambulance_id=amb.id,
                tracker_id=amb.tracker_id,
                label=amb.tracker_id or f"AMB-{amb.id}",
                latitude=amb.latitude,
                longitude=amb.longitude,
                speed_kmh=amb.speed_kmh,
                heading=amb.heading,
                is_simulated=amb.is_simulated,
                confidence=last_ev.confidence if last_ev else None,
                detected_at=amb.last_detected_at or amb.last_seen,
                emergency_status=em_stage,
                operation_id=op.id,
                operation_status=op.status,
                signal_priority_active=(
                    op.status in OPEN_OPERATION_STATUSES
                    and light.is_emergency_override
                    and light.controlled_by_ambulance_id == amb.id
                ),
                confirmed_passage_at=op.passed_at,
                distance_meters=round(dist, 1),
            )
        )

    # Also include recent direct detections on this signal that had no operation row
    ev_rows = (
        db.query(models.AmbulanceEvent)
        .filter(models.AmbulanceEvent.traffic_light_id == light.id)
        .order_by(models.AmbulanceEvent.timestamp.desc())
        .limit(15)
        .all()
    )
    for ev in ev_rows:
        if ev.ambulance_id and ev.ambulance_id not in seen_amb_ids:
            amb = (
                db.query(models.Ambulance)
                .filter(models.Ambulance.id == ev.ambulance_id)
                .first()
            )
            if not amb:
                continue
            seen_amb_ids.add(amb.id)
            dist = haversine_meters(amb.latitude, amb.longitude, light.latitude, light.longitude)
            ambulance_activities.append(
                schemas.SignalAmbulanceActivityOut(
                    ambulance_id=amb.id,
                    tracker_id=amb.tracker_id,
                    label=amb.tracker_id or f"AMB-{amb.id}",
                    latitude=amb.latitude,
                    longitude=amb.longitude,
                    speed_kmh=amb.speed_kmh,
                    heading=amb.heading,
                    is_simulated=amb.is_simulated,
                    confidence=ev.confidence,
                    detected_at=ev.detected_at or ev.timestamp,
                    emergency_status="detected",
                    signal_priority_active=False,
                    distance_meters=round(dist, 1),
                )
            )

    # Unified Signal-Specific History
    history: list[schemas.SignalHistoryEventOut] = []
    sig_logs = (
        db.query(models.TrafficSignalLog)
        .filter(models.TrafficSignalLog.traffic_light_id == light.id)
        .order_by(models.TrafficSignalLog.changed_at.desc())
        .limit(25)
        .all()
    )
    for lg in sig_logs:
        cat = "emergency" if "emergency" in lg.reason or "override" in lg.reason else "signal_state"
        history.append(
            schemas.SignalHistoryEventOut(
                id=f"SIGLOG-{lg.id}",
                category=cat,
                title=f"Signal {lg.previous_state.upper()} -> {lg.new_state.upper()}",
                details=f"Reason: {lg.reason}"
                + (f" (Op #{lg.operation_id})" if lg.operation_id else ""),
                timestamp=lg.changed_at,
                is_simulated=False,
            )
        )

    for p in recent_passages_rows:
        history.append(
            schemas.SignalHistoryEventOut(
                id=f"PASS-{p.id}",
                category="passage",
                title=f"Confirmed Ambulance Passage (AMB-{p.ambulance_id})",
                details=f"Method: {p.passage_method}, Direction: {p.passage_direction or '-'}",
                timestamp=p.passed_at,
                is_simulated=False,
            )
        )

    for ev in ev_rows:
        history.append(
            schemas.SignalHistoryEventOut(
                id=f"DET-{ev.id}",
                category="detection",
                title=f"Ambulance Detected ({ev.tracker_id or f'AMB-{ev.ambulance_id}'})",
                details=(
                    f"Confidence {ev.confidence:.0%}" if ev.confidence is not None else "AI detection"
                ),
                timestamp=ev.detected_at or ev.timestamp,
                is_simulated=False,
            )
        )

    for st_ev in stats_summary.recent_events[:10]:
        history.append(
            schemas.SignalHistoryEventOut(
                id=f"STATS-{st_ev.id}",
                category="traffic_stats",
                title=f"Traffic Stats ({st_ev.camera_id})",
                details=(
                    f"Cars={st_ev.cars if st_ev.cars is not None else '-'}, "
                    f"Persons={st_ev.persons if st_ev.persons is not None else '-'}, "
                    f"Amb={st_ev.ambulances if st_ev.ambulances is not None else '-'}"
                ),
                timestamp=st_ev.event_timestamp,
                is_simulated=st_ev.is_simulated,
            )
        )

    history.sort(key=lambda h: h.timestamp, reverse=True)

    return schemas.SignalDashboardOut(
        server_time=now,
        signal=map_light,
        intersection_id=inter_id,
        intersection_name=inter.name if inter else None,
        camera=cam_info,
        ai_status=schemas.AIConnectionStatusOut(**ai_monitor.snapshot(now)),
        traffic_stats=stats_summary,
        ambulances=ambulance_activities,
        passages=[
            schemas.AmbulancePassageOut.model_validate(p) for p in recent_passages_rows
        ],
        history=history[:40],
    )
