from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime
from typing import Any, Optional

from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session

from .. import models, schemas
from ..config import settings
from ..logging_config import logger
from ..realtime import ai_monitor
from .traffic_service import (
    haversine_meters,
    on_ambulance_moved,
    register_ambulance,
)

ALLOWED_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/jpg", "image/png"}
ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png"}
_GARBLED_QMARKS_RE = re.compile(r"^[\?\s\.,_-]+$")


def _detect_image_type(header_bytes: bytes) -> Optional[str]:
    if header_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    return None


async def save_validated_image(image: UploadFile) -> str:
    """Validate MIME type, extension, magic bytes, and size before saving to UPLOAD_DIR."""
    if image.content_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail="Only JPG or PNG images are allowed")

    filename = image.filename or ""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Invalid image file extension")

    chunks: list[bytes] = []
    total = 0
    chunk_size = 64 * 1024
    while True:
        chunk = await image.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > settings.MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"Image exceeds max size of {settings.MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
            )
        chunks.append(chunk)

    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded image file is empty")

    detected_ext = _detect_image_type(raw[:16])
    if detected_ext is None:
        raise HTTPException(status_code=400, detail="File content is not a valid JPG or PNG image")

    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    safe_name = f"{uuid.uuid4().hex}.{detected_ext}"
    full_path = os.path.join(settings.UPLOAD_DIR, safe_name)
    with open(full_path, "wb") as f:
        f.write(raw)

    return full_path.replace("\\", "/")


def _is_stale_timestamp(
    incoming_ts: Optional[datetime],
    last_ts: Optional[datetime],
    now: datetime,
) -> Optional[str]:
    if incoming_ts is None:
        return None
    age_seconds = (now - incoming_ts).total_seconds()
    if age_seconds > settings.MAX_EVENT_AGE_SECONDS:
        return f"Event timestamp is too old ({int(age_seconds)}s)"
    if last_ts is not None and incoming_ts < last_ts:
        return "Out-of-order timestamp older than latest recorded detection"
    return None


def _is_duplicate_event(
    db: Session,
    amb: models.Ambulance,
    camera_id: Optional[str],
    lat: float,
    lng: float,
    now: datetime,
) -> Optional[models.AmbulanceEvent]:
    cutoff = now.timestamp() - settings.EVENT_DEDUP_SECONDS
    recent = (
        db.query(models.AmbulanceEvent)
        .filter(models.AmbulanceEvent.ambulance_id == amb.id)
        .order_by(models.AmbulanceEvent.timestamp.desc())
        .first()
    )
    if not recent or not recent.timestamp:
        return None
    if recent.timestamp.timestamp() < cutoff:
        return None
    if camera_id and recent.camera_id and recent.camera_id == camera_id:
        return recent
    if recent.latitude is not None and recent.longitude is not None:
        if haversine_meters(lat, lng, recent.latitude, recent.longitude) < 35.0:
            return recent
    return None


def _sanitize_location_name(
    raw_name: Optional[str],
    camera: Optional[models.Camera],
) -> tuple[Optional[str], Optional[str]]:
    """
    Detect non-UTF-8 console replacement strings (e.g. '????? ????????').
    Never replace missing location with fake values; fall back only to configured Camera.location_name.
    """
    warning = None
    cleaned = raw_name.strip() if raw_name else None
    if cleaned and ("??" in cleaned or _GARBLED_QMARKS_RE.match(cleaned) or "\ufffd" in cleaned):
        warning = "Corrupted or non-UTF-8 location_name received from sender"
        logger.warning("Corrupted location_name detected (%r); discarding garbled text", cleaned)
        cleaned = None

    if cleaned is None and camera is not None and camera.location_name:
        cleaned = camera.location_name

    return cleaned, warning


def _resolve_camera(camera_id: Optional[str], db: Session, now: datetime) -> Optional[models.Camera]:
    if not camera_id:
        return None
    cam = db.query(models.Camera).filter(models.Camera.camera_id == camera_id).first()
    if cam:
        cam.last_seen_at = now
        cam.last_detection_at = now
        db.flush()
    return cam


def _build_telemetry_quality(
    speed_kmh: Optional[float],
    heading: Optional[float],
    camera_id: Optional[str],
    location_name: Optional[str],
    encoding_warning: Optional[str] = None,
    is_stale: bool = False,
) -> schemas.TelemetryQualityOut:
    return schemas.TelemetryQualityOut(
        has_speed=speed_kmh is not None,
        has_heading=heading is not None,
        has_camera_id=bool(camera_id),
        has_location_name=bool(location_name),
        encoding_warning=encoding_warning,
        is_stale=is_stale,
    )


def process_ai_detection(
    payload: schemas.AIEventIn,
    db: Session,
    image_path: Optional[str] = None,
) -> tuple[schemas.AIEventOut, list[dict[str, Any]]]:
    """
    Unified AI detection pipeline used by both HTTP /ai/events and Kafka consumer.
    Never invents speed_kmh, heading, camera_id, or location_name when absent.
    """
    now = models.utcnow()
    events_to_publish: list[dict[str, Any]] = []

    ai_transition = ai_monitor.record_activity(now)
    if ai_transition == "online":
        events_to_publish.append(
            {
                "type": "ai_connection_status",
                "status": "online",
                "last_seen_at": now.isoformat(),
            }
        )

    if payload.confidence < settings.MIN_AI_CONFIDENCE:
        logger.info(
            "Ignored low-confidence detection for tracker=%s confidence=%.3f",
            payload.tracker_id,
            payload.confidence,
        )
        return (
            schemas.AIEventOut(
                status="ignored",
                message=(
                    f"Confidence {payload.confidence:.2f} below threshold "
                    f"{settings.MIN_AI_CONFIDENCE:.2f}"
                ),
            ),
            events_to_publish,
        )

    existing_amb = (
        db.query(models.Ambulance)
        .filter(models.Ambulance.tracker_id == payload.tracker_id)
        .first()
        if payload.tracker_id
        else None
    )
    stale_reason = _is_stale_timestamp(
        payload.timestamp,
        existing_amb.last_detected_at if existing_amb else None,
        now,
    )
    if stale_reason:
        logger.warning(
            "Rejected stale AI event for tracker=%s: %s", payload.tracker_id, stale_reason
        )
        return (
            schemas.AIEventOut(
                status="stale_ignored",
                ambulance_id=existing_amb.id if existing_amb else None,
                telemetry_quality=_build_telemetry_quality(
                    payload.speed_kmh, payload.heading, payload.camera_id, payload.location_name, is_stale=True
                ),
                message=stale_reason,
            ),
            events_to_publish,
        )

    camera = _resolve_camera(payload.camera_id, db, now)
    clean_location, encoding_warning = _sanitize_location_name(payload.location_name, camera)
    camera_location = camera.location_name if camera else None

    effective_heading = (
        payload.heading
        if payload.heading is not None
        else (camera.approach_heading if camera and camera.approach_heading is not None else None)
    )

    amb = register_ambulance(
        tracker_id=payload.tracker_id,
        lat=payload.latitude,
        lng=payload.longitude,
        road_id=camera.road_id if camera else None,
        is_simulated=payload.is_simulated,
        db=db,
        speed_kmh=payload.speed_kmh,
        heading=effective_heading,
        priority=payload.priority,
        detected_at=payload.timestamp or now,
        set_en_route=True,
    )
    if payload.route_waypoints is not None:
        amb.route_waypoints_json = json.dumps(payload.route_waypoints)
        db.flush()

    traffic_action, signal_events = on_ambulance_moved(amb, db)
    events_to_publish.extend(signal_events)

    quality = _build_telemetry_quality(
        amb.speed_kmh,
        amb.heading,
        payload.camera_id,
        clean_location,
        encoding_warning=encoding_warning,
        is_stale=False,
    )

    dup = _is_duplicate_event(
        db, amb, payload.camera_id, payload.latitude, payload.longitude, now
    )
    deduplicated = dup is not None
    if dup is not None:
        event_id = dup.id
        saved_image = dup.image_path
    else:
        event_row = models.AmbulanceEvent(
            timestamp=now,
            detected_at=payload.timestamp or now,
            ambulance_id=amb.id,
            tracker_id=amb.tracker_id,
            camera_id=payload.camera_id,
            camera_location=camera_location,
            traffic_light_id=(
                traffic_action.get("opened_light_id") if traffic_action else None
            ),
            location_name=clean_location,
            latitude=payload.latitude,
            longitude=payload.longitude,
            image_path=image_path,
            confidence=payload.confidence,
            data_quality=json.dumps(quality.model_dump()),
            user_id=None,
        )
        db.add(event_row)
        db.flush()
        event_id = event_row.id
        saved_image = image_path

    route_pts = payload.route_waypoints
    if route_pts is None and amb.route_waypoints_json:
        try:
            parsed = json.loads(amb.route_waypoints_json)
            if isinstance(parsed, list):
                route_pts = parsed
        except Exception:
            route_pts = None

    events_to_publish.append(
        {
            "type": "ambulance_event",
            "event_id": event_id,
            "deduplicated": deduplicated,
            "ambulance": {
                "id": amb.id,
                "tracker_id": amb.tracker_id,
                "label": amb.tracker_id or f"AMB-{amb.id}",
                "lat": amb.latitude,
                "lng": amb.longitude,
                "status": amb.status,
                "priority": amb.priority,
                "speed_kmh": amb.speed_kmh,
                "heading": amb.heading,
                "is_simulated": amb.is_simulated,
                "route_waypoints": route_pts,
                "active_operation_id": traffic_action.get("operation_id") if traffic_action else None,
                "confidence": payload.confidence,
                "camera_id": payload.camera_id,
                "camera_location": camera_location,
                "location_name": clean_location,
                "last_seen": amb.last_seen.isoformat(),
                "detected_at": (payload.timestamp or now).isoformat(),
            },
            "telemetry_quality": quality.model_dump(),
            "traffic_action": traffic_action,
        }
    )

    return (
        schemas.AIEventOut(
            status="success",
            event_id=event_id,
            ambulance_id=amb.id,
            deduplicated=deduplicated,
            image_path=saved_image,
            telemetry_quality=quality,
            traffic_action=(
                schemas.TrafficActionOut(**traffic_action) if traffic_action else None
            ),
            message="Event processed (deduplicated)" if deduplicated else "Event processed",
        ),
        events_to_publish,
    )


def process_ambulance_location(
    ambulance_ref: str,
    payload: schemas.AILocationIn,
    db: Session,
) -> tuple[schemas.AILocationOut, list[dict[str, Any]]]:
    now = models.utcnow()
    events_to_publish: list[dict[str, Any]] = []

    ai_transition = ai_monitor.record_activity(now)
    if ai_transition == "online":
        events_to_publish.append(
            {
                "type": "ai_connection_status",
                "status": "online",
                "last_seen_at": now.isoformat(),
            }
        )

    clean_ref = ambulance_ref.strip()
    amb = (
        db.query(models.Ambulance)
        .filter(models.Ambulance.tracker_id == clean_ref.upper())
        .first()
    )
    if not amb and clean_ref.isdigit():
        amb = (
            db.query(models.Ambulance)
            .filter(models.Ambulance.id == int(clean_ref))
            .first()
        )
    if not amb:
        raise HTTPException(status_code=404, detail="Ambulance not found")

    stale_reason = _is_stale_timestamp(payload.timestamp, amb.last_detected_at, now)
    if stale_reason:
        return (
            schemas.AILocationOut(
                status="stale_ignored",
                ambulance_id=amb.id,
                updated=False,
                telemetry_quality=_build_telemetry_quality(
                    amb.speed_kmh, amb.heading, payload.camera_id, None, is_stale=True
                ),
                message=stale_reason,
            ),
            events_to_publish,
        )

    camera = _resolve_camera(payload.camera_id, db, now)

    amb.latitude = payload.latitude
    amb.longitude = payload.longitude
    if payload.speed_kmh is not None:
        amb.speed_kmh = payload.speed_kmh
    if payload.heading is not None:
        amb.heading = payload.heading
    if payload.priority is not None:
        amb.priority = payload.priority
    if payload.is_simulated is not None:
        amb.is_simulated = payload.is_simulated
    if payload.route_waypoints is not None:
        amb.route_waypoints_json = json.dumps(payload.route_waypoints)
    if camera and camera.road_id is not None:
        amb.road_id = camera.road_id
    if payload.timestamp is not None:
        amb.last_detected_at = payload.timestamp
    amb.last_seen = now
    db.flush()

    traffic_action, signal_events = on_ambulance_moved(amb, db)
    events_to_publish.extend(signal_events)

    logger.info(
        "AI detection processed: tracker=%s lat=%.6f lng=%.6f speed=%s heading=%s -> action=%s",
        amb.tracker_id or clean_ref,
        payload.latitude,
        payload.longitude,
        payload.speed_kmh,
        payload.heading,
        traffic_action,
    )

    nearest_id = traffic_action.get("opened_light_id") if traffic_action else None
    nearest_name = traffic_action.get("opened_light") if traffic_action else None
    light_state = None
    if nearest_id:
        light_obj = (
            db.query(models.TrafficLight)
            .filter(models.TrafficLight.id == nearest_id)
            .first()
        )
        if light_obj:
            light_state = light_obj.current_state

    quality = _build_telemetry_quality(
        amb.speed_kmh,
        amb.heading,
        payload.camera_id,
        camera.location_name if camera else None,
        is_stale=False,
    )

    route_pts = payload.route_waypoints
    if route_pts is None and amb.route_waypoints_json:
        try:
            parsed = json.loads(amb.route_waypoints_json)
            if isinstance(parsed, list):
                route_pts = parsed
        except Exception:
            route_pts = None

    events_to_publish.append(
        {
            "type": "ambulance_updated",
            "ambulance": {
                "id": amb.id,
                "tracker_id": amb.tracker_id,
                "label": amb.tracker_id or f"AMB-{amb.id}",
                "lat": amb.latitude,
                "lng": amb.longitude,
                "status": amb.status,
                "priority": amb.priority,
                "speed_kmh": amb.speed_kmh,
                "heading": amb.heading,
                "is_simulated": amb.is_simulated,
                "route_waypoints": route_pts,
                "active_operation_id": traffic_action.get("operation_id") if traffic_action else None,
                "camera_id": payload.camera_id,
                "camera_location": camera.location_name if camera else None,
                "last_seen": amb.last_seen.isoformat(),
                "detected_at": (
                    amb.last_detected_at.isoformat() if amb.last_detected_at else None
                ),
            },
            "telemetry_quality": quality.model_dump(),
            "traffic_action": traffic_action,
        }
    )

    return (
        schemas.AILocationOut(
            status="success",
            ambulance_id=amb.id,
            updated=True,
            nearest_light=nearest_name,
            nearest_light_id=nearest_id,
            light_state=light_state,
            telemetry_quality=quality,
            traffic_action=(
                schemas.TrafficActionOut(**traffic_action) if traffic_action else None
            ),
        ),
        events_to_publish,
    )
