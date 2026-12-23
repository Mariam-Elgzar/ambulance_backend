import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..config import settings
from ..database import SessionLocal, get_db
from ..kafka_client import publish_many
from ..realtime import ai_monitor, camera_frame_hub, realtime_hub
from ..services.overpass_service import (
    fetch_overpass_signals,
    upsert_overpass_signals,
)
from ..services.traffic_stats_service import (
    assign_camera,
    build_signal_dashboard,
    build_signal_list,
    build_traffic_stats_summary,
    ensure_default_camera,
    get_camera_assignment,
)
from ..services.traffic_service import (
    OPEN_OPERATION_STATUSES,
    compute_light_timing,
    congestion_color,
    release_ambulance_operations,
    traffic_critical_section,
)

router = APIRouter(prefix="/traffic", tags=["Traffic"])


def _build_passage_stats(db: Session, limit: int = 50) -> schemas.PassageStatsOut:
    total = db.query(func.count(models.AmbulancePassage.id)).scalar() or 0
    by_light_rows = (
        db.query(
            models.AmbulancePassage.traffic_light_id,
            func.count(models.AmbulancePassage.id),
        )
        .group_by(models.AmbulancePassage.traffic_light_id)
        .all()
    )
    by_inter_rows = (
        db.query(
            models.AmbulancePassage.intersection_id,
            func.count(models.AmbulancePassage.id),
        )
        .filter(models.AmbulancePassage.intersection_id.isnot(None))
        .group_by(models.AmbulancePassage.intersection_id)
        .all()
    )
    by_amb_rows = (
        db.query(
            models.AmbulancePassage.ambulance_id,
            func.count(models.AmbulancePassage.id),
        )
        .group_by(models.AmbulancePassage.ambulance_id)
        .all()
    )
    recent = (
        db.query(models.AmbulancePassage)
        .order_by(models.AmbulancePassage.passed_at.desc())
        .limit(limit)
        .all()
    )
    lights_all = db.query(models.TrafficLight).order_by(models.TrafficLight.id).all()
    links_all = db.query(models.IntersectionLight).all()
    light_to_inter = {lk.traffic_light_id: lk.intersection_id for lk in links_all}
    by_light_map = {lid: cnt for lid, cnt in by_light_rows}
    by_light_details = [
        schemas.LightPassageSummaryOut(
            traffic_light_id=l.id,
            light_name=l.name,
            intersection_id=light_to_inter.get(l.id),
            passage_count=by_light_map.get(l.id, 0),
        )
        for l in lights_all
    ]
    return schemas.PassageStatsOut(
        total_passages=total,
        by_light=by_light_map,
        by_light_details=by_light_details,
        by_intersection={iid: cnt for iid, cnt in by_inter_rows},
        by_ambulance={aid: cnt for aid, cnt in by_amb_rows},
        recent_passages=[
            schemas.AmbulancePassageOut.model_validate(p) for p in recent
        ],
    )


def build_map_state(db: Session) -> schemas.MapStateOut:
    now = models.utcnow()
    lights = db.query(models.TrafficLight).order_by(models.TrafficLight.id).all()
    roads = db.query(models.Road).order_by(models.Road.id).all()
    ambulances = db.query(models.Ambulance).order_by(models.Ambulance.id).all()
    intersections = db.query(models.Intersection).order_by(models.Intersection.id).all()
    links = db.query(models.IntersectionLight).all()
    crossings = db.query(models.PedestrianCrossing).order_by(models.PedestrianCrossing.id).all()

    active_ops = (
        db.query(models.EmergencyOperation)
        .filter(models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES))
        .order_by(models.EmergencyOperation.started_at.desc())
        .all()
    )

    passage_stats = _build_passage_stats(db, limit=30)
    passages_by_light: dict[int, list[schemas.AmbulancePassageOut]] = {}
    all_recent_passages = (
        db.query(models.AmbulancePassage)
        .order_by(models.AmbulancePassage.passed_at.desc())
        .limit(200)
        .all()
    )
    for p in all_recent_passages:
        bucket = passages_by_light.setdefault(p.traffic_light_id, [])
        if len(bucket) < 5:
            bucket.append(schemas.AmbulancePassageOut.model_validate(p))

    inter_by_id = {i.id: i for i in intersections}
    lights_by_id = {l.id: l for l in lights}
    light_to_link = {lk.traffic_light_id: lk for lk in links}
    crossing_by_inter = {c.intersection_id: c for c in crossings}

    intersection_to_lights: dict[int, list[int]] = {}
    intersection_links_map: dict[int, dict[int, models.IntersectionLight]] = {}
    for lk in sorted(links, key=lambda x: (x.phase_order, x.traffic_light_id)):
        intersection_to_lights.setdefault(lk.intersection_id, []).append(lk.traffic_light_id)
        intersection_links_map.setdefault(lk.intersection_id, {})[lk.traffic_light_id] = lk

    amb_active_op = {}
    for op in active_ops:
        if op.ambulance_id not in amb_active_op:
            amb_active_op[op.ambulance_id] = op.id

    map_lights: list[schemas.MapLightOut] = []
    for l in lights:
        lk = light_to_link.get(l.id)
        inter_id = lk.intersection_id if lk else None
        inter = inter_by_id.get(inter_id) if inter_id else None
        members = [lights_by_id[lid] for lid in intersection_to_lights.get(inter_id, []) if lid in lights_by_id] if inter_id else [l]
        links_map = intersection_links_map.get(inter_id, {}) if inter_id else {}
        crossing = crossing_by_inter.get(inter_id) if inter_id else None
        timing = compute_light_timing(l, inter, members, links_map, crossing, now)

        map_lights.append(
            schemas.MapLightOut(
                id=l.id,
                osm_node_id=l.osm_node_id,
                name=l.name,
                lat=l.latitude,
                lng=l.longitude,
                approach_heading=l.approach_heading,
                direction_label=l.direction_label or (lk.direction_label if lk else None),
                intersection_id=inter_id,
                phase_group=lk.phase_group if lk else 0,
                state=l.current_state,
                green_seconds=l.current_green_seconds,
                phase_started_at=timing["phase_started_at"],
                phase_ends_at=timing["phase_ends_at"],
                remaining_seconds=timing["remaining_seconds"],
                next_state=timing["next_state"],
                next_phase_duration_seconds=timing["next_phase_duration_seconds"],
                control_mode=timing["control_mode"],
                phase_mode_label=timing["phase_mode_label"],
                congestion=l.congestion_level,
                is_emergency=l.is_emergency_override,
                is_pedestrian_priority=l.pedestrian_override,
                controlled_by_ambulance_id=l.controlled_by_ambulance_id,
                override_expires_at=l.override_expires_at,
                passage_count=passage_stats.by_light.get(l.id, 0),
                recent_passages=passages_by_light.get(l.id, []),
                updated_at=l.updated_at,
            )
        )

    map_roads: list[schemas.MapRoadOut] = []
    for r in roads:
        waypoints = None
        if r.waypoints_json:
            try:
                parsed = json.loads(r.waypoints_json)
                if isinstance(parsed, list):
                    waypoints = parsed
            except Exception:
                waypoints = None

        is_stale_road = bool(
            r.last_observation_at is not None
            and (now - r.last_observation_at).total_seconds() > settings.CONGESTION_STALE_SECONDS
        )
        effective_level = "unknown" if (is_stale_road or r.congestion_level == "unknown") else r.congestion_level
        map_roads.append(
            schemas.MapRoadOut(
                id=r.id,
                name=r.name,
                traffic_light_id=r.traffic_light_id,
                intersection_id=r.intersection_id,
                direction_label=r.direction_label,
                start_lat=r.start_latitude,
                start_lng=r.start_longitude,
                end_lat=r.end_latitude,
                end_lng=r.end_longitude,
                waypoints=waypoints,
                congestion=effective_level,
                color=congestion_color(effective_level),
                vehicle_count=r.vehicle_count,
                traffic_density=r.traffic_density,
                average_speed_kmh=r.average_speed_kmh,
                is_standstill=bool(r.is_standstill and not is_stale_road),
                is_stale=is_stale_road,
                last_observation_at=r.last_observation_at,
                updated_at=r.updated_at,
            )
        )

    map_ambulances: list[schemas.MapAmbulanceOut] = []
    from ..services.traffic_service import haversine_meters

    for a in ambulances:
        is_stale_amb = (now - a.last_seen).total_seconds() > settings.STALE_AMBULANCE_SECONDS
        route_pts = None
        if a.route_waypoints_json:
            try:
                parsed = json.loads(a.route_waypoints_json)
                if isinstance(parsed, list):
                    route_pts = parsed
            except Exception:
                route_pts = None
        upcoming = []
        for inter in intersections:
            if inter.latitude is not None and inter.longitude is not None:
                if haversine_meters(a.latitude, a.longitude, inter.latitude, inter.longitude) <= settings.APPROACH_DISTANCE_METERS:
                    upcoming.append(inter.name)
        map_ambulances.append(
            schemas.MapAmbulanceOut(
                id=a.id,
                tracker_id=a.tracker_id,
                label=a.tracker_id or f"AMB-{a.id}",
                lat=a.latitude,
                lng=a.longitude,
                status=a.status,
                priority=a.priority,
                speed_kmh=a.speed_kmh,
                heading=a.heading,
                road_id=a.road_id,
                is_simulated=a.is_simulated,
                is_stale=is_stale_amb,
                last_seen=a.last_seen,
                last_detected_at=a.last_detected_at,
                active_operation_id=amb_active_op.get(a.id),
                route_waypoints=route_pts,
                upcoming_intersections=upcoming,
            )
        )

    cam_assignment = get_camera_assignment("CAM-001", db, now=now)
    traffic_stats = build_traffic_stats_summary(
        db,
        traffic_light_id=cam_assignment.traffic_light_id,
        intersection_id=cam_assignment.intersection_id,
        camera_id="CAM-001",
        period="today",
    )

    return schemas.MapStateOut(
        server_time=now,
        stale_ambulance_seconds=settings.STALE_AMBULANCE_SECONDS,
        ai_status=schemas.AIConnectionStatusOut(**ai_monitor.snapshot(now)),
        traffic_lights=map_lights,
        roads=map_roads,
        ambulances=map_ambulances,
        intersections=[
            schemas.MapIntersectionOut(
                id=inter.id,
                name=inter.name,
                lat=inter.latitude,
                lng=inter.longitude,
                active_light_id=inter.active_light_id,
                target_light_id=inter.target_light_id,
                phase_state=inter.phase_state,
                is_emergency_mode=inter.is_emergency_mode,
                clearance_ends_at=inter.clearance_ends_at,
                light_ids=intersection_to_lights.get(inter.id, []),
                passage_count=passage_stats.by_intersection.get(inter.id, 0),
                pedestrian_state=(
                    crossing_by_inter[inter.id].pedestrian_state
                    if inter.id in crossing_by_inter
                    else None
                ),
            )
            for inter in intersections
        ],
        active_operations=[
            schemas.EmergencyOperationOut.model_validate(op) for op in active_ops
        ],
        pedestrian_crossings=[
            schemas.PedestrianCrossingOut.model_validate(c) for c in crossings
        ],
        passage_stats=passage_stats,
        camera_assignment=cam_assignment,
        traffic_stats=traffic_stats,
    )


@router.get("/stream")
async def traffic_stream(request: Request):
    """
    SSE Endpoint: Sends initial Live Map snapshot on connect,
    then streams real-time deltas with keepalive heartbeats and disconnect cleanup.
    """
    queue = realtime_hub.subscribe()

    db = SessionLocal()
    try:
        initial_snapshot = build_map_state(db).model_dump(mode="json")
    finally:
        db.close()

    async def event_generator():
        try:
            yield f"data: {json.dumps({'type': 'snapshot', **initial_snapshot}, ensure_ascii=False)}\n\n"
            last_heartbeat = asyncio.get_running_loop().time()
            while True:
                if await request.is_disconnected():
                    break
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=0.5)
                    yield f"data: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"
                    last_heartbeat = asyncio.get_running_loop().time()
                except asyncio.TimeoutError:
                    now_mono = asyncio.get_running_loop().time()
                    if now_mono - last_heartbeat >= settings.SSE_HEARTBEAT_SECONDS:
                        yield "event: heartbeat\ndata: {}\n\n"
                        last_heartbeat = now_mono
        except asyncio.CancelledError:
            pass
        finally:
            realtime_hub.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/map", response_model=schemas.MapStateOut)
def get_map_state(db: Session = Depends(get_db)):
    return build_map_state(db)


@router.get("/intersections", response_model=list[schemas.MapIntersectionOut])
def list_intersections(db: Session = Depends(get_db)):
    return build_map_state(db).intersections


@router.get("/intersections/{intersection_id}/signals", response_model=list[schemas.MapLightOut])
def list_intersection_signals(intersection_id: int, db: Session = Depends(get_db)):
    state = build_map_state(db)
    inter = next((i for i in state.intersections if i.id == intersection_id), None)
    if not inter:
        raise HTTPException(status_code=404, detail="Intersection not found")
    return [l for l in state.traffic_lights if l.intersection_id == intersection_id]


@router.get("/signals", response_model=list[schemas.SignalListItemOut])
def list_all_signals(db: Session = Depends(get_db)):
    items = build_signal_list(db)
    db.commit()
    return items


@router.get("/signals/{signal_id}/dashboard", response_model=schemas.SignalDashboardOut)
def get_signal_dashboard(
    signal_id: int,
    period: str = Query("today", pattern="^(today|last_hour|session|all)$"),
    source: str = Query("all", pattern="^(all|ai|simulated)$"),
    session_id: str | None = Query(None),
    db: Session = Depends(get_db),
):
    return build_signal_dashboard(
        signal_id, db, period=period, source_filter=source, session_id=session_id
    )


@router.get("/sessions", response_model=list[schemas.MonitoringSessionOut])
def list_monitoring_sessions(
    camera_id: str | None = Query(None),
    traffic_light_id: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    q = db.query(models.MonitoringSession)
    if camera_id:
        q = q.filter(models.MonitoringSession.camera_id == camera_id.strip().upper())
    if traffic_light_id is not None:
        q = q.filter(models.MonitoringSession.traffic_light_id == traffic_light_id)
    return q.order_by(models.MonitoringSession.started_at.desc()).limit(limit).all()


@router.get("/cameras/{camera_id}/status", response_model=schemas.SignalCameraInfoOut)
def get_camera_stream_status(camera_id: str, db: Session = Depends(get_db)):
    cam_key = camera_id.strip().upper()
    cam = db.query(models.Camera).filter(models.Camera.camera_id == cam_key).first()
    if cam is None:
        return schemas.SignalCameraInfoOut(
            camera_id=cam_key, is_assigned=False, stream_status="no_camera"
        )
    frame_state = camera_frame_hub.get_status(cam_key)
    return schemas.SignalCameraInfoOut(
        camera_id=cam.camera_id,
        camera_name=cam.name,
        is_assigned=(cam.traffic_light_id is not None),
        assignment_version=cam.assignment_version,
        assigned_at=cam.assigned_at,
        last_detection_at=cam.last_detection_at,
        stream_status=frame_state["status"],
        last_frame_at=frame_state["last_frame_at"],
        seconds_since_last_frame=frame_state["seconds_since_last_frame"],
        frame_seq=frame_state["frame_seq"],
        stream_url=f"/traffic/cameras/{cam.camera_id}/stream",
    )


@router.get("/cameras/{camera_id}/frame")
def get_latest_camera_frame(camera_id: str):
    frame, _ = camera_frame_hub.get_latest(camera_id)
    if not frame:
        raise HTTPException(status_code=404, detail="No camera frame available yet")
    return Response(content=frame, media_type="image/jpeg")


@router.get("/cameras/{camera_id}/stream")
async def stream_camera_mjpeg(camera_id: str, request: Request):
    """MJPEG stream of live frames received from the Python AI camera script."""
    cam_key = camera_id.strip().upper()
    queue = camera_frame_hub.subscribe(cam_key)

    async def mjpeg_generator():
        try:
            latest, _ = camera_frame_hub.get_latest(cam_key)
            if latest:
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(latest)}\r\n\r\n".encode("ascii")
                    + latest
                    + b"\r\n"
                )
            while True:
                if await request.is_disconnected():
                    break
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=1.0)
                    yield (
                        b"--frame\r\nContent-Type: image/jpeg\r\n"
                        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                        + frame
                        + b"\r\n"
                    )
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            pass
        finally:
            camera_frame_hub.unsubscribe(cam_key, queue)

    return StreamingResponse(
        mjpeg_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/stats", response_model=schemas.TrafficStatsSummaryOut)
def get_traffic_stats(
    traffic_light_id: int | None = Query(None, ge=1),
    intersection_id: int | None = Query(None, ge=1),
    camera_id: str = Query("CAM-001"),
    period: str = Query("today", pattern="^(today|last_hour|session|all)$"),
    source: str = Query("all", pattern="^(all|ai|simulated)$"),
    session_id: str | None = Query(None),
    db: Session = Depends(get_db),
):
    return build_traffic_stats_summary(
        db,
        traffic_light_id=traffic_light_id,
        intersection_id=intersection_id,
        camera_id=camera_id,
        period=period,
        source_filter=source,
        session_id=session_id,
    )


@router.get("/cameras", response_model=list[schemas.CameraAssignmentOut])
def list_traffic_cameras(db: Session = Depends(get_db)):
    ensure_default_camera(db, "CAM-001")
    db.commit()
    cams = db.query(models.Camera).order_by(models.Camera.camera_id).all()
    return [get_camera_assignment(c.camera_id, db) for c in cams]


@router.get("/cameras/{camera_id}/assignment", response_model=schemas.CameraAssignmentOut)
def get_camera_active_assignment(camera_id: str, db: Session = Depends(get_db)):
    out = get_camera_assignment(camera_id, db)
    db.commit()
    return out


@router.put("/cameras/{camera_id}/assignment", response_model=schemas.CameraAssignmentOut)
async def update_camera_assignment(
    camera_id: str,
    payload: schemas.CameraAssignmentIn,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    with traffic_critical_section():
        out, events = assign_camera(
            camera_id=camera_id,
            intersection_id=payload.intersection_id,
            traffic_light_id=payload.traffic_light_id,
            user_id=current_user.id,
            notes=payload.notes,
            db=db,
        )
        db.commit()

    await publish_many(events)
    return out


@router.get("/ambulances", response_model=list[schemas.MapAmbulanceOut])
def list_ambulances(
    include_stale: bool = Query(True),
    db: Session = Depends(get_db),
):
    ambs = build_map_state(db).ambulances
    if not include_stale:
        return [a for a in ambs if not a.is_stale and a.status in ("en_route", "on_scene")]
    return ambs


@router.get("/pedestrians", response_model=list[schemas.PedestrianCrossingOut])
def list_pedestrian_crossings(db: Session = Depends(get_db)):
    rows = db.query(models.PedestrianCrossing).order_by(models.PedestrianCrossing.id).all()
    return [schemas.PedestrianCrossingOut.model_validate(c) for c in rows]


@router.get("/passages", response_model=schemas.PassageStatsOut)
def get_passage_stats(
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    return _build_passage_stats(db, limit=limit)


@router.get("/operations", response_model=list[schemas.EmergencyOperationOut])
def list_operations(
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    return (
        db.query(models.EmergencyOperation)
        .order_by(models.EmergencyOperation.started_at.desc())
        .limit(limit)
        .all()
    )


@router.get("/signal-logs", response_model=list[schemas.SignalLogOut])
def list_signal_logs(
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    return (
        db.query(models.TrafficSignalLog)
        .order_by(models.TrafficSignalLog.changed_at.desc())
        .limit(limit)
        .all()
    )


@router.get("/events")
def list_operational_events(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """Unified recent operational events feed for the Live Map side panel."""
    items = []
    det_rows = (
        db.query(models.AmbulanceEvent)
        .order_by(models.AmbulanceEvent.timestamp.desc())
        .limit(limit)
        .all()
    )
    for ev in det_rows:
        items.append(
            {
                "id": f"DET-{ev.id}",
                "type": "AMBULANCE_DETECTED",
                "location": ev.location_name or ev.camera_location or "Monitored intersection",
                "lat": ev.latitude,
                "lng": ev.longitude,
                "signal_id": ev.traffic_light_id,
                "vehicle_id": ev.tracker_id or (f"AMB-{ev.ambulance_id}" if ev.ambulance_id else None),
                "timestamp": ev.timestamp.isoformat(),
                "severity": "HIGH",
                "status": "ACTIVE",
                "description": (
                    f"Confidence {ev.confidence:.0%}" if ev.confidence is not None else "AI detection"
                ),
                "source": "BACKEND",
            }
        )

    pass_rows = (
        db.query(models.AmbulancePassage)
        .order_by(models.AmbulancePassage.passed_at.desc())
        .limit(limit)
        .all()
    )
    for p in pass_rows:
        items.append(
            {
                "id": f"PASS-{p.id}",
                "type": "EMERGENCY_VEHICLE_PASSED",
                "location": f"Intersection #{p.intersection_id}" if p.intersection_id else f"Signal #{p.traffic_light_id}",
                "signal_id": p.traffic_light_id,
                "vehicle_id": f"AMB-{p.ambulance_id}",
                "timestamp": p.passed_at.isoformat(),
                "severity": "LOW",
                "status": "RESOLVED",
                "description": f"Passed via {p.passage_method}",
                "source": "BACKEND",
            }
        )

    items.sort(key=lambda x: x["timestamp"], reverse=True)
    return items[:limit]


@router.get("/system-logs")
def list_system_logs(
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    rows = (
        db.query(models.SystemLog)
        .order_by(models.SystemLog.created_at.desc())
        .limit(limit)
        .all()
    )
    return [
        {
            "id": r.id,
            "level": r.level,
            "category": r.category,
            "message": r.message,
            "details": r.details,
            "notified_admin": r.notified_admin,
            "created_at": r.created_at,
        }
        for r in rows
    ]


@router.post("/lights/sync-overpass", response_model=schemas.OverpassSyncOut)
async def sync_traffic_lights_from_overpass(
    payload: schemas.OverpassSyncIn,
    db: Session = Depends(get_db),
):
    """Detect real traffic signals via OpenStreetMap Overpass API and add them to the Live Map."""
    try:
        nodes = await fetch_overpass_signals(
            payload.south, payload.west, payload.north, payload.east
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Overpass API request failed: {type(exc).__name__}")

    stats = upsert_overpass_signals(nodes, db)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    snapshot = build_map_state(db).model_dump(mode="json")
    await publish_many([{"type": "snapshot", **snapshot}])
    return schemas.OverpassSyncOut(**stats)


@router.patch("/ambulances/{ambulance_id}/status", response_model=schemas.MapAmbulanceOut)
async def update_ambulance_status(
    ambulance_id: int,
    payload: schemas.AmbulanceStatusUpdate,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    amb = db.query(models.Ambulance).filter(models.Ambulance.id == ambulance_id).first()
    if not amb:
        raise HTTPException(status_code=404, detail="Ambulance not found")

    events = []
    try:
        with traffic_critical_section():
            amb.status = payload.status
            amb.last_seen = models.utcnow()
            if payload.status != "en_route":
                events.extend(release_ambulance_operations(amb, "admin_status_update", db))
            db.commit()
    except Exception:
        db.rollback()
        raise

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
                "last_seen": amb.last_seen.isoformat(),
            },
        }
    )
    await publish_many(events)

    return schemas.MapAmbulanceOut(
        id=amb.id,
        tracker_id=amb.tracker_id,
        label=amb.tracker_id or f"AMB-{amb.id}",
        lat=amb.latitude,
        lng=amb.longitude,
        status=amb.status,
        priority=amb.priority,
        speed_kmh=amb.speed_kmh,
        heading=amb.heading,
        road_id=amb.road_id,
        is_simulated=amb.is_simulated,
        is_stale=False,
        last_seen=amb.last_seen,
        last_detected_at=amb.last_detected_at,
        active_operation_id=None,
    )
