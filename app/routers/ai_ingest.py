from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..database import get_db
from ..kafka_client import publish_many, publish_traffic_update
from ..logging_config import logger
from ..realtime import ai_monitor, camera_frame_hub
from ..services.ai_service import (
    _detect_image_type,
    process_ai_detection,
    process_ambulance_location,
    save_validated_image,
)
from ..services.traffic_stats_service import (
    process_traffic_stats,
    resolve_session_for_camera,
    start_monitoring_session,
    stop_monitoring_session,
)
from ..services.traffic_service import (
    OPEN_OPERATION_STATUSES,
    handle_pedestrian_observation,
    traffic_critical_section,
    update_road_congestion,
)

router = APIRouter(prefix="/ai", tags=["AI Integration"])


async def _parse_ai_event_request(
    request: Request,
) -> tuple[schemas.AIEventIn, Optional[str]]:
    content_type = request.headers.get("content-type", "").lower()

    if "multipart/form-data" in content_type or "application/x-www-form-urlencoded" in content_type:
        form = await request.form()
        raw_data = {
            "tracker_id": form.get("tracker_id") or form.get("plate_number") or None,
            "latitude": form.get("latitude"),
            "longitude": form.get("longitude"),
            "confidence": form.get("confidence"),
            "speed_kmh": form.get("speed_kmh") or None,
            "heading": form.get("heading") or None,
            "priority": form.get("priority") or 1,
            "camera_id": form.get("camera_id") or None,
            "location_name": form.get("location_name") or None,
            "timestamp": form.get("timestamp") or None,
        }
        try:
            payload = schemas.AIEventIn(**raw_data)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors())

        image_path = None
        image_field = form.get("image")
        if isinstance(image_field, UploadFile) or (
            hasattr(image_field, "read") and getattr(image_field, "filename", None)
        ):
            image_path = await save_validated_image(image_field)  # type: ignore[arg-type]

        return payload, image_path

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON request body")

    try:
        payload = schemas.AIEventIn(**body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors())
    return payload, None


# ============================================================
# 1. Ambulance detection event (JSON or multipart+image)
# ============================================================
@router.post("/events", response_model=schemas.AIEventOut)
async def receive_ai_event(
    request: Request,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    payload, image_path = await _parse_ai_event_request(request)

    try:
        with traffic_critical_section():
            response, events = process_ai_detection(payload, db, image_path=image_path)
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Failed processing AI detection event: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to process detection event")

    await publish_many(events)
    return response


# ============================================================
# 1b. AI Traffic Statistics Ingestion (Persons, Cars, Motorcycles, Buses, Trucks, Ambulances)
# ============================================================
@router.post("/traffic-stats", response_model=schemas.AITrafficStatsOut)
async def ingest_traffic_stats(
    payload: schemas.AITrafficStatsIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    try:
        with traffic_critical_section():
            response, events = process_traffic_stats(payload, db)
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Failed processing AI traffic stats: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to process traffic statistics")

    await publish_many(events)
    return response


# ============================================================
# 2. High-frequency ambulance position update
# ============================================================
@router.post("/ambulances/{plate}/location", response_model=schemas.AILocationOut)
async def update_ambulance_location(
    plate: str,
    payload: schemas.AILocationIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    try:
        with traffic_critical_section():
            response, events = process_ambulance_location(plate, payload, db)
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Failed updating ambulance location for %s: %s", plate, exc)
        raise HTTPException(status_code=500, detail="Failed to update ambulance location")

    await publish_many(events)
    return response


# ============================================================
# 3. Vehicle-counting / Road congestion update
# ============================================================
@router.post("/roads/{road_id}/congestion", response_model=schemas.AICongestionOut)
async def report_congestion(
    road_id: int,
    payload: schemas.AICongestionIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    now = models.utcnow()
    ai_transition = ai_monitor.record_activity(now)
    extra_events = []
    if ai_transition == "online":
        extra_events.append(
            {"type": "ai_connection_status", "status": "online", "last_seen_at": now.isoformat()}
        )

    try:
        with traffic_critical_section():
            result, events = update_road_congestion(
                road_id=road_id,
                congestion_level=payload.congestion_level,
                db=db,
                vehicle_count=payload.vehicle_count,
                density=payload.density,
                average_speed_kmh=payload.average_speed_kmh,
                is_standstill=payload.is_standstill,
                confidence=payload.confidence,
                camera_id=payload.camera_id or payload.source,
                observed_at=payload.timestamp,
            )
            if not result:
                db.rollback()
                raise HTTPException(status_code=404, detail="Road not found")
            db.commit()
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        logger.exception("Failed updating congestion for road %s: %s", road_id, exc)
        raise HTTPException(status_code=500, detail="Failed to update road congestion")

    await publish_many(extra_events + events)
    return schemas.AICongestionOut(
        status="stale_ignored" if result.get("stale_ignored") else "success",
        road_id=result["road_id"],
        intersection_id=result.get("intersection_id"),
        congestion_level=result["congestion_level"],
        color=result["color"],
        vehicle_count=result.get("vehicle_count"),
        is_standstill=bool(result.get("is_standstill", False)),
    )


# ============================================================
# 4. Pedestrian detection observation
# ============================================================
@router.post("/pedestrians", response_model=schemas.AIPedestrianOut)
async def report_pedestrian_observation(
    payload: schemas.AIPedestrianIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    now = models.utcnow()
    ai_transition = ai_monitor.record_activity(now)
    extra_events = []
    if ai_transition == "online":
        extra_events.append(
            {"type": "ai_connection_status", "status": "online", "last_seen_at": now.isoformat()}
        )

    try:
        with traffic_critical_section():
            result, events = handle_pedestrian_observation(
                intersection_id=payload.intersection_id,
                crossing_id=payload.crossing_id,
                traffic_light_id=payload.traffic_light_id,
                pedestrians_present=payload.pedestrians_present,
                waiting_count=payload.waiting_count,
                crossing_occupied=payload.crossing_occupied,
                confidence=payload.confidence,
                camera_id=payload.camera_id,
                observed_at=payload.timestamp,
                db=db,
            )
            db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        db.rollback()
        logger.exception("Failed processing pedestrian observation: %s", exc)
        raise HTTPException(status_code=500, detail="Failed to process pedestrian observation")

    await publish_many(extra_events + events)
    return schemas.AIPedestrianOut(**result)


# ============================================================
# 5. Camera registration & lookup
# ============================================================
@router.post("/cameras", response_model=schemas.CameraOut, status_code=201)
def register_camera(
    payload: schemas.CameraIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    cam = (
        db.query(models.Camera)
        .filter(models.Camera.camera_id == payload.camera_id.strip())
        .first()
    )
    if cam:
        cam.name = payload.name
        cam.location_name = payload.location_name
        cam.latitude = payload.latitude
        cam.longitude = payload.longitude
        cam.road_id = payload.road_id
        cam.intersection_id = payload.intersection_id
        cam.traffic_light_id = payload.traffic_light_id
        cam.approach_heading = payload.approach_heading
        cam.is_active = True
    else:
        cam = models.Camera(
            camera_id=payload.camera_id.strip(),
            name=payload.name,
            location_name=payload.location_name,
            latitude=payload.latitude,
            longitude=payload.longitude,
            road_id=payload.road_id,
            intersection_id=payload.intersection_id,
            traffic_light_id=payload.traffic_light_id,
            approach_heading=payload.approach_heading,
        )
        db.add(cam)
    db.commit()
    db.refresh(cam)
    return cam


@router.get("/cameras", response_model=list[schemas.CameraOut])
def list_cameras(
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    return db.query(models.Camera).order_by(models.Camera.camera_id).all()


def _fast_validate_frame_bytes(raw_bytes: bytes, img_type: str) -> bool:
    """Fast header + trailer sanity check to avoid per-frame CPU decode."""
    if img_type == "jpg":
        return (
            len(raw_bytes) >= 4
            and raw_bytes[:3] == b"\xff\xd8\xff"
            and b"\xff\xd9" in raw_bytes[-16:]
        )
    if img_type == "png":
        return (
            len(raw_bytes) >= 24
            and raw_bytes[:8] == b"\x89PNG\r\n\x1a\n"
            and b"IEND" in raw_bytes[-16:]
        )
    return False


@router.post("/cameras/{camera_id}/frame")
async def ingest_camera_frame(
    camera_id: str,
    request: Request,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    """Receive a live JPEG/PNG video frame from the Python AI camera script."""
    from ..config import settings
    from ..services.traffic_stats_service import ensure_default_camera

    cam_key = camera_id.strip().upper()
    if not cam_key:
        raise HTTPException(status_code=400, detail="Invalid camera_id")

    content_type = request.headers.get("content-type", "").lower()
    raw_bytes: bytes = b""
    source = "ai"
    explicit_session_id = request.query_params.get("session_id") or request.headers.get("X-Session-Id")
    source_type = request.query_params.get("source_type")

    if "multipart/form-data" in content_type:
        form = await request.form()
        source = str(form.get("source") or "ai")
        if not explicit_session_id and form.get("session_id"):
            explicit_session_id = str(form.get("session_id"))
        if not source_type and form.get("source_type"):
            source_type = str(form.get("source_type"))
        file_field = form.get("frame") or form.get("image")
        if file_field is not None and hasattr(file_field, "read"):
            raw_bytes = await file_field.read()  # type: ignore[union-attr]
    else:
        raw_bytes = await request.body()

    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty camera frame payload")
    if len(raw_bytes) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Frame exceeds max allowed size")
    img_type = _detect_image_type(raw_bytes[:16])
    if img_type is None or not _fast_validate_frame_bytes(raw_bytes, img_type):
        raise HTTPException(status_code=400, detail="Frame must be valid JPEG or PNG bytes")

    # Run full Pillow verify only on the first frame of a stream to keep hot-path latency <1ms
    _, existing_meta = camera_frame_hub.get_latest(cam_key)
    if existing_meta is None:
        try:
            from io import BytesIO
            from PIL import Image

            with Image.open(BytesIO(raw_bytes)) as img:
                img.verify()
        except Exception:
            raise HTTPException(status_code=400, detail="Corrupted or unreadable image frame")

    now = models.utcnow()
    sess_events: list[dict] = []
    cached = camera_frame_hub.get_cached_session(cam_key)
    cache_valid = (
        cached is not None
        and (explicit_session_id is None or explicit_session_id == cached["session_uid"])
        and (source_type is None or source_type == cached["source_type"])
    )

    if cache_valid and cached is not None:
        session_uid = cached["session_uid"]
        resolved_source_type = cached["source_type"]
        should_flush, pending = camera_frame_hub.record_frame_for_db_flush(cam_key, now)
        if should_flush:
            db.query(models.Camera).filter(models.Camera.camera_id == cam_key).update(
                {"last_seen_at": now}
            )
            db.query(models.MonitoringSession).filter(
                models.MonitoringSession.session_uid == session_uid
            ).update(
                {
                    "frame_count": models.MonitoringSession.frame_count + pending,
                    "last_activity_at": now,
                }
            )
            db.commit()
    else:
        cam = db.query(models.Camera).filter(models.Camera.camera_id == cam_key).first()
        if cam is None and cam_key == "CAM-001":
            cam = ensure_default_camera(db, cam_key)
        if cam is not None:
            cam.last_seen_at = now

        sess, sess_events = resolve_session_for_camera(
            cam_key, explicit_session_id, source_type, db
        )
        sess.frame_count = (sess.frame_count or 0) + 1
        db.commit()
        session_uid = sess.session_uid
        resolved_source_type = sess.source_type
        camera_frame_hub.set_cached_session(cam_key, session_uid, resolved_source_type, now)

    # Camera frame streaming is tracked independently from AI model inference health.
    meta = camera_frame_hub.publish_frame(cam_key, raw_bytes, source=source)
    if meta.get("transition") == "streaming":
        sess_events.append(
            {
                "type": "camera_stream_status",
                "camera_id": cam_key,
                "stream_status": "streaming",
                "last_frame_at": meta["received_at"].isoformat(),
                "frame_seq": meta["frame_seq"],
            }
        )
    if sess_events:
        await publish_many(sess_events)
    return {
        "status": "ok",
        "camera_id": cam_key,
        "session_id": session_uid,
        "source_type": resolved_source_type,
        "frame_seq": meta["frame_seq"],
        "bytes": meta["bytes"],
        "received_at": meta["received_at"].isoformat(),
    }


@router.post("/sessions/start", response_model=schemas.MonitoringSessionOut)
async def start_ai_session(
    payload: schemas.MonitoringSessionStartIn,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    with traffic_critical_section():
        sess, events = start_monitoring_session(
            camera_id=payload.camera_id,
            source_type=payload.source_type,
            source_name=payload.source_name,
            traffic_light_id=payload.traffic_light_id,
            force_new=payload.force_new,
            db=db,
        )
        db.commit()
        db.refresh(sess)
    camera_frame_hub.invalidate_session(sess.camera_id)
    await publish_many(events)
    return sess


@router.post("/sessions/{session_id}/stop", response_model=schemas.MonitoringSessionOut)
async def stop_ai_session(
    session_id: str,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    with traffic_critical_section():
        sess, events = stop_monitoring_session(session_id, db)
        db.commit()
        db.refresh(sess)
    camera_frame_hub.invalidate_session(sess.camera_id)
    await publish_many(events)
    return sess


@router.get("/sessions/active", response_model=Optional[schemas.MonitoringSessionOut])
def get_active_ai_session(
    camera_id: str = "CAM-001",
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    return (
        db.query(models.MonitoringSession)
        .filter(
            models.MonitoringSession.camera_id == camera_id.strip().upper(),
            models.MonitoringSession.status == "active",
        )
        .order_by(models.MonitoringSession.started_at.desc())
        .first()
    )


@router.post("/ambulances/{plate}/complete")
async def complete_ambulance_trip(
    plate: str,
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    """Mark an ambulance as available and release any remaining open operations."""
    from ..services.traffic_service import release_ambulance_operations

    clean_ref = plate.strip()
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

    with traffic_critical_section():
        amb.status = "available"
        amb.last_seen = models.utcnow()
        events = release_ambulance_operations(amb, "trip_completed", db)
        db.commit()

    events.append(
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
                "last_seen": amb.last_seen.isoformat(),
            },
        }
    )
    await publish_many(events)
    return {"status": "ok", "ambulance_id": amb.id, "ambulance_status": amb.status}


# ============================================================
# 6. AI Heartbeat & Health Check
# ============================================================
@router.post("/heartbeat")
async def ai_heartbeat(_: bool = Depends(auth.verify_ai_key)):
    now = models.utcnow()
    transition = ai_monitor.record_activity(now, kind="heartbeat")
    if transition == "online":
        await publish_traffic_update(
            {
                "type": "ai_connection_status",
                "status": "online",
                "last_seen_at": now.isoformat(),
                "last_heartbeat_at": now.isoformat(),
            }
        )
    return {"status": "ok", **ai_monitor.snapshot(now)}


@router.get("/health")
async def ai_health(
    db: Session = Depends(get_db),
    _: bool = Depends(auth.verify_ai_key),
):
    now = models.utcnow()
    cams = db.query(models.Camera).order_by(models.Camera.camera_id).all()
    camera_streams = {
        c.camera_id: camera_frame_hub.get_status(c.camera_id, now=now) for c in cams
    }
    return {
        "status": "ok",
        "server_time": now.isoformat() + "Z",
        "ai_connection": ai_monitor.snapshot(now),
        "camera_streams": camera_streams,
        "ambulances_count": db.query(models.Ambulance).count(),
        "lights_count": db.query(models.TrafficLight).count(),
        "intersections_count": db.query(models.Intersection).count(),
        "active_operations_count": db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES))
        .count(),
    }
