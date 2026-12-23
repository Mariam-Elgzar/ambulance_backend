from __future__ import annotations

import random
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from math import atan2, cos, degrees, radians, sin, sqrt
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..logging_config import logger

# Protects all signal state machine read-modify-write sequences from concurrent race conditions
_traffic_lock = threading.RLock()

# Lifecycle states that keep an operation "open" (not yet terminal).
OPEN_OPERATION_STATUSES = (
    "pending",
    "queued",
    "clearing",
    "active",
    "entered_intersection",
)
# States where the ambulance has been granted priority (green or confirmed inside).
ENGAGED_OPERATION_STATUSES = ("active", "entered_intersection")


@contextmanager
def traffic_critical_section():
    """
    Serialize an entire mutation + commit sequence for the traffic state machine.

    Service functions already take the re-entrant lock, but the database commit used to
    happen after the lock was released, allowing two requests to interleave between flush
    and commit. Callers that write signal/operation state must wrap the commit in this
    context so the backend remains the single source of truth.
    """
    with _traffic_lock:
        yield



# ============================================================
# 1. Geometry, Color & Timing Helpers
# ============================================================
def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two coordinates in meters."""
    r = 6371000.0
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlambda = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2) ** 2
    return 2.0 * r * sqrt(a)


def bearing_degrees(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial compass bearing in degrees [0, 360) from point 1 to point 2."""
    phi1, phi2 = radians(lat1), radians(lat2)
    dlambda = radians(lon2 - lon1)
    x = sin(dlambda) * cos(phi2)
    y = cos(phi1) * sin(phi2) - sin(phi1) * cos(phi2) * cos(dlambda)
    return (degrees(atan2(x, y)) + 360.0) % 360.0


def angle_diff_degrees(a: float, b: float) -> float:
    """Smallest angular difference between two headings [0, 180]."""
    diff = abs((a - b) % 360.0)
    return 360.0 - diff if diff > 180.0 else diff


def congestion_color(level: str) -> str:
    return {
        "low": "green",
        "medium": "yellow",
        "high": "orange",
        "standstill": "red",
        "unknown": "gray",
    }.get(level, "gray")


def classify_congestion(
    explicit_level: Optional[str] = None,
    vehicle_count: Optional[int] = None,
    average_speed_kmh: Optional[float] = None,
    is_standstill: Optional[bool] = None,
) -> tuple[str, bool]:
    """
    Classify road traffic condition using model-provided state or calibrated thresholds.
    A road becomes 'standstill' (RED) only when standstill is explicitly detected or
    speed <= STANDSTILL_SPEED_KMH with heavy vehicle queue, or vehicle_count exceeds CONGESTION_HIGH_MAX_VEHICLES.
    """
    if is_standstill is True or explicit_level == "standstill":
        return "standstill", True

    if (
        average_speed_kmh is not None
        and average_speed_kmh <= settings.STANDSTILL_SPEED_KMH
        and (vehicle_count is None or vehicle_count > settings.CONGESTION_MEDIUM_MAX_VEHICLES)
    ):
        return "standstill", True

    if explicit_level in ("low", "medium", "high"):
        return explicit_level, False

    if vehicle_count is not None:
        if vehicle_count > settings.CONGESTION_HIGH_MAX_VEHICLES:
            return "standstill", True
        if vehicle_count > settings.CONGESTION_MEDIUM_MAX_VEHICLES:
            return "high", False
        if vehicle_count > settings.CONGESTION_LOW_MAX_VEHICLES:
            return "medium", False
        return "low", False

    return "low", False


def get_green_time_by_hour(light: Optional[models.TrafficLight] = None) -> int:
    hour = models.utcnow().hour
    if 0 <= hour < 6:
        base = 40
    elif 6 <= hour < 10:
        base = 60
    elif 10 <= hour < 16:
        base = 70
    elif 16 <= hour < 20:
        base = 90
    else:
        base = 60
    if light is not None and light.default_green_seconds:
        return max(30, int((base + light.default_green_seconds) / 2))
    return base


def calculate_smart_green_time(
    distance_meters: float,
    speed_kmh: Optional[float],
    congestion_level: Optional[str],
) -> int:
    speed_ms = max(speed_kmh if speed_kmh is not None else 25.0, 10.0) / 3.6
    travel_time = max(0.0, distance_meters) / speed_ms

    buffer_seconds = 40.0
    if congestion_level == "standstill":
        travel_time *= 1.8
        buffer_seconds += 35.0
    elif congestion_level == "high":
        travel_time *= 1.5
        buffer_seconds += 20.0
    elif congestion_level == "medium":
        travel_time *= 1.2
        buffer_seconds += 10.0

    total_time = int(travel_time + buffer_seconds)
    return max(
        settings.MIN_EMERGENCY_GREEN_SECONDS,
        min(total_time, settings.MAX_EMERGENCY_GREEN_SECONDS),
    )


def compute_light_timing(
    light: models.TrafficLight,
    intersection: Optional[models.Intersection],
    members: list[models.TrafficLight],
    links_by_light: dict[int, models.IntersectionLight],
    crossing: Optional[models.PedestrianCrossing],
    now: datetime,
) -> dict[str, Any]:
    """Compute backend-authoritative phase start/end, remaining seconds, next state & mode."""
    if light.is_emergency_override or (
        intersection is not None and intersection.phase_state == "emergency"
    ):
        control_mode = "emergency"
        phase_mode_label = "Emergency Active"
    elif (
        intersection is not None
        and intersection.phase_state in ("yellow_clearance", "all_red")
        and intersection.is_emergency_mode
    ):
        control_mode = "emergency"
        phase_mode_label = "Returning to Normal Cycle"
    elif light.pedestrian_override or (
        intersection is not None and intersection.phase_state in ("pedestrian", "ped_clearance")
    ):
        control_mode = "pedestrian"
        phase_mode_label = "Pedestrian Priority"
    else:
        control_mode = "normal"
        phase_mode_label = "Normal Cycle"

    started_at = light.state_entered_at or light.updated_at or now
    ends_at: Optional[datetime] = None
    next_state: Optional[str] = None
    next_dur: Optional[int] = None

    if light.current_state == "green":
        if light.is_emergency_override and light.override_expires_at:
            ends_at = light.override_expires_at
        else:
            ends_at = started_at + timedelta(seconds=light.current_green_seconds)
        next_state = "yellow"
        next_dur = settings.YELLOW_CLEARANCE_SECONDS

    elif light.current_state == "yellow":
        ends_at = (
            intersection.clearance_ends_at
            if intersection and intersection.clearance_ends_at
            else started_at + timedelta(seconds=settings.YELLOW_CLEARANCE_SECONDS)
        )
        next_state = "red"
        next_dur = settings.ALL_RED_CLEARANCE_SECONDS

    else:  # red
        if intersection is not None:
            if intersection.phase_state == "all_red" and intersection.clearance_ends_at:
                # Determine which light(s) turn green next
                next_ids = _next_normal_phase_light_ids(intersection, members, links_by_light)
                if intersection.target_light_id == light.id or (
                    intersection.target_light_id is None and light.id in next_ids
                ):
                    ends_at = intersection.clearance_ends_at
                    next_state = "green"
                    next_dur = light.current_green_seconds
            elif intersection.phase_state in ("pedestrian", "ped_clearance"):
                ped_end = (
                    crossing.phase_ends_at
                    if crossing and crossing.phase_ends_at
                    else intersection.clearance_ends_at
                )
                if ped_end is not None:
                    next_ids = _next_normal_phase_light_ids(intersection, members, links_by_light)
                    if light.id in next_ids:
                        ends_at = ped_end + timedelta(seconds=settings.ALL_RED_CLEARANCE_SECONDS)
                        next_state = "green"
                        next_dur = light.current_green_seconds
            elif intersection.phase_state == "normal" and not intersection.is_emergency_mode:
                active = next(
                    (m for m in members if m.id == intersection.active_light_id and m.current_state == "green"),
                    None,
                )
                if active is not None and active.id != light.id:
                    next_ids = _next_normal_phase_light_ids(intersection, members, links_by_light)
                    if light.id in next_ids:
                        active_start = active.state_entered_at or active.updated_at or now
                        ends_at = active_start + timedelta(
                            seconds=active.current_green_seconds
                            + settings.YELLOW_CLEARANCE_SECONDS
                            + settings.ALL_RED_CLEARANCE_SECONDS
                        )
                        next_state = "green"
                        next_dur = light.current_green_seconds
            elif intersection.phase_state == "yellow_clearance" and intersection.clearance_ends_at:
                next_ids = _next_normal_phase_light_ids(intersection, members, links_by_light)
                if intersection.target_light_id == light.id or (
                    intersection.target_light_id is None and light.id in next_ids
                ):
                    ends_at = intersection.clearance_ends_at + timedelta(
                        seconds=settings.ALL_RED_CLEARANCE_SECONDS
                    )
                    next_state = "green"
                    next_dur = light.current_green_seconds

    remaining: Optional[int] = None
    if ends_at is not None:
        remaining = max(0, int((ends_at - now).total_seconds() + 0.99))

    return {
        "phase_started_at": started_at,
        "phase_ends_at": ends_at,
        "remaining_seconds": remaining,
        "next_state": next_state,
        "next_phase_duration_seconds": next_dur,
        "control_mode": control_mode,
        "phase_mode_label": phase_mode_label,
    }


# ============================================================
# 2. Intersection, Conflict Matrix & Audit Helpers
# ============================================================
def _record_signal_change(
    light: models.TrafficLight,
    new_state: str,
    reason: str,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
    intersection: Optional[models.Intersection] = None,
    ambulance_id: Optional[int] = None,
    operation_id: Optional[int] = None,
) -> None:
    prev_state = light.current_state
    if prev_state == new_state:
        return

    light.current_state = new_state
    light.state_entered_at = now
    light.updated_at = now

    inter_id = intersection.id if intersection else None
    db.add(
        models.TrafficSignalLog(
            traffic_light_id=light.id,
            intersection_id=inter_id,
            ambulance_id=ambulance_id,
            operation_id=operation_id,
            previous_state=prev_state,
            new_state=new_state,
            reason=reason,
            changed_at=now,
        )
    )

    members = _get_intersection_lights(intersection, db) if intersection else [light]
    links_by_light = _get_links_by_light(intersection.id, db) if intersection else {}
    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == inter_id)
        .first()
        if inter_id
        else None
    )
    timing = compute_light_timing(light, intersection, members, links_by_light, crossing, now)

    events.append(
        {
            "type": "light_state_changed",
            "light_id": light.id,
            "id": light.id,
            "traffic_light_id": light.id,
            "name": light.name,
            "intersection_id": inter_id,
            "operation_id": operation_id,
            "ambulance_id": ambulance_id or light.controlled_by_ambulance_id,
            "previous_state": prev_state,
            "current_state": new_state,
            "state": new_state,
            "is_emergency": light.is_emergency_override,
            "is_pedestrian_priority": light.pedestrian_override,
            "control_mode": timing["control_mode"],
            "phase_mode_label": timing["phase_mode_label"],
            "green_seconds": light.current_green_seconds,
            "phase_start_time": timing["phase_started_at"].isoformat(),
            "phase_started_at": timing["phase_started_at"].isoformat(),
            "phase_end_time": (
                timing["phase_ends_at"].isoformat() if timing["phase_ends_at"] else None
            ),
            "phase_ends_at": (
                timing["phase_ends_at"].isoformat() if timing["phase_ends_at"] else None
            ),
            "remaining_seconds": timing["remaining_seconds"],
            "next_state": timing["next_state"],
            "next_phase": timing["next_state"],
            "next_phase_duration_seconds": timing["next_phase_duration_seconds"],
            "controlled_by_ambulance_id": light.controlled_by_ambulance_id,
            "override_expires_at": (
                light.override_expires_at.isoformat() if light.override_expires_at else None
            ),
            "reason": reason,
            "updated_at": now.isoformat(),
        }
    )


def _get_links_by_light(
    intersection_id: int, db: Session
) -> dict[int, models.IntersectionLight]:
    links = (
        db.query(models.IntersectionLight)
        .filter(models.IntersectionLight.intersection_id == intersection_id)
        .all()
    )
    return {lk.traffic_light_id: lk for lk in links}


def _are_lights_conflicting(
    light_a_id: int,
    light_b_id: int,
    intersection_id: Optional[int],
    links_by_light: dict[int, models.IntersectionLight],
    db: Session,
) -> bool:
    """
    Determine whether two lights conflict inside an intersection:
    1. Explicit SignalConflict row takes precedence.
    2. Otherwise, lights sharing the same phase_group (when distinct groups or explicit grouping exist)
       are non-conflicting; different phase_groups conflict.
    """
    if light_a_id == light_b_id:
        return False

    if intersection_id is not None:
        explicit = (
            db.query(models.SignalConflict)
            .filter(
                models.SignalConflict.intersection_id == intersection_id,
                (
                    (
                        (models.SignalConflict.light_a_id == light_a_id)
                        & (models.SignalConflict.light_b_id == light_b_id)
                    )
                    | (
                        (models.SignalConflict.light_a_id == light_b_id)
                        & (models.SignalConflict.light_b_id == light_a_id)
                    )
                ),
            )
            .first()
        )
        if explicit is not None:
            return bool(explicit.is_conflicting)

    lk_a = links_by_light.get(light_a_id)
    lk_b = links_by_light.get(light_b_id)
    if lk_a is not None and lk_b is not None:
        return lk_a.phase_group != lk_b.phase_group

    return True


def _get_or_create_intersection_for_light(
    light: models.TrafficLight, db: Session
) -> tuple[models.Intersection, list[models.TrafficLight]]:
    link = (
        db.query(models.IntersectionLight)
        .filter(models.IntersectionLight.traffic_light_id == light.id)
        .first()
    )
    if link:
        intersection = (
            db.query(models.Intersection)
            .filter(models.Intersection.id == link.intersection_id)
            .first()
        )
        if intersection:
            return intersection, _get_intersection_lights(intersection, db)

    all_lights = db.query(models.TrafficLight).order_by(models.TrafficLight.id).all()
    linked_ids = {
        row[0] for row in db.query(models.IntersectionLight.traffic_light_id).all()
    }
    group = [light]
    for candidate in all_lights:
        if candidate.id == light.id or candidate.id in linked_ids:
            continue
        if (
            haversine_meters(
                light.latitude, light.longitude, candidate.latitude, candidate.longitude
            )
            <= settings.CROSSING_FALLBACK_DISTANCE_METERS
        ):
            group.append(candidate)

    avg_lat = sum(l.latitude for l in group) / len(group)
    avg_lng = sum(l.longitude for l in group) / len(group)
    base_name = f"Intersection - {light.name}"
    name = base_name
    suffix = 1
    while db.query(models.Intersection).filter(models.Intersection.name == name).first():
        suffix += 1
        name = f"{base_name} ({suffix})"

    now = models.utcnow()
    intersection = models.Intersection(
        name=name,
        latitude=avg_lat,
        longitude=avg_lng,
        phase_state="normal",
        phase_started_at=now,
        is_emergency_mode=False,
        updated_at=now,
    )
    db.add(intersection)
    db.flush()

    for idx, member in enumerate(group):
        db.add(
            models.IntersectionLight(
                intersection_id=intersection.id,
                traffic_light_id=member.id,
                phase_order=idx,
                phase_group=idx,
                direction_label=member.direction_label,
            )
        )
        if member.current_state in ("green", "yellow") and intersection.active_light_id is None:
            intersection.active_light_id = member.id

    db.flush()
    return intersection, group


def _get_intersection_lights(
    intersection: Optional[models.Intersection], db: Session
) -> list[models.TrafficLight]:
    if intersection is None:
        return []
    links = (
        db.query(models.IntersectionLight)
        .filter(models.IntersectionLight.intersection_id == intersection.id)
        .order_by(models.IntersectionLight.phase_order, models.IntersectionLight.traffic_light_id)
        .all()
    )
    if not links:
        return []
    light_ids = [lk.traffic_light_id for lk in links]
    by_id = {
        l.id: l
        for l in db.query(models.TrafficLight)
        .filter(models.TrafficLight.id.in_(light_ids))
        .all()
    }
    return [by_id[lid] for lid in light_ids if lid in by_id]


def _next_normal_phase_light_ids(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    links_by_light: dict[int, models.IntersectionLight],
) -> list[int]:
    """
    Return all lights in the next phase *group*, not merely the next light in the list.

    Multi-light groups (parallel non-conflicting movements) must stay together; advancing by
    one light would otherwise re-select the same group forever and never reach the next phase.
    """
    if not members:
        return []

    groups: list[tuple[int, int, list[int]]] = []  # (order, group_key, light_ids)
    group_index: dict[Any, int] = {}
    for order, member in enumerate(members):
        link = links_by_light.get(member.id)
        group_key = link.phase_group if link is not None else ("light", member.id)
        if group_key not in group_index:
            group_index[group_key] = len(groups)
            groups.append((order, group_key, []))
        groups[group_index[group_key]][2].append(member.id)

    current_group = None
    for _order, group_key, light_ids in groups:
        if intersection.active_light_id in light_ids:
            current_group = group_key
            break
    if current_group is None:
        return list(groups[0][2])

    idx = group_index[current_group]
    return list(groups[(idx + 1) % len(groups)][2])



def find_nearest_traffic_light(
    lat: float,
    lng: float,
    db: Session,
    max_distance_meters: Optional[float] = None,
    heading: Optional[float] = None,
    speed_kmh: Optional[float] = None,
) -> Optional[models.TrafficLight]:
    max_dist = (
        max_distance_meters
        if max_distance_meters is not None
        else settings.APPROACH_DISTANCE_METERS
    )
    lights = db.query(models.TrafficLight).all()
    if not lights:
        return None

    nearest: Optional[models.TrafficLight] = None
    min_dist = max_dist
    fallback_nearest: Optional[models.TrafficLight] = None
    fallback_min_dist = max_dist
    is_moving = speed_kmh is not None and speed_kmh > 5.0

    for light in lights:
        d = haversine_meters(lat, lng, light.latitude, light.longitude)
        if d >= max_dist:
            continue

        bearing_ok = True
        if heading is not None and is_moving and d > 25.0:
            to_light_bearing = bearing_degrees(lat, lng, light.latitude, light.longitude)
            if angle_diff_degrees(heading, to_light_bearing) > 95.0:
                bearing_ok = False

        if not bearing_ok and d > settings.INTERSECTION_ENTRY_RADIUS_METERS:
            continue

        if bearing_ok and d < fallback_min_dist:
            fallback_min_dist = d
            fallback_nearest = light
        elif d <= settings.INTERSECTION_ENTRY_RADIUS_METERS and d < fallback_min_dist:
            fallback_min_dist = d
            fallback_nearest = light

        if heading is not None and light.approach_heading is not None and is_moving:
            if angle_diff_degrees(heading, light.approach_heading) > settings.HEADING_TOLERANCE_DEGREES:
                continue

        if d < min_dist:
            min_dist = d
            nearest = light

    return nearest or fallback_nearest


def find_crossing_lights(light: models.TrafficLight, db: Session) -> list[models.TrafficLight]:
    inter, members = _get_or_create_intersection_for_light(light, db)
    links = _get_links_by_light(inter.id, db)
    return [
        m
        for m in members
        if m.id != light.id and _are_lights_conflicting(light.id, m.id, inter.id, links, db)
    ]


# ============================================================
# 3. Exact-Once Passage Tracking
# ============================================================
def _record_ambulance_passage(
    op: models.EmergencyOperation,
    method: str,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> Optional[models.AmbulancePassage]:
    """
    Record an ambulance passage ONLY when an emergency operation completes by actually passing.
    Enforces exact-once per (operation_id, traffic_light_id).
    """
    if op.traffic_light_id is None:
        return None

    existing = (
        db.query(models.AmbulancePassage)
        .filter(
            models.AmbulancePassage.operation_id == op.id,
            models.AmbulancePassage.traffic_light_id == op.traffic_light_id,
        )
        .first()
    )
    if existing:
        return existing

    light_obj = (
        db.query(models.TrafficLight)
        .filter(models.TrafficLight.id == op.traffic_light_id)
        .first()
    )
    amb_obj = (
        db.query(models.Ambulance)
        .filter(models.Ambulance.id == op.ambulance_id)
        .first()
    )
    direction_str = None
    if light_obj and light_obj.direction_label:
        direction_str = light_obj.direction_label
    elif amb_obj and amb_obj.heading is not None:
        direction_str = f"{round(amb_obj.heading)}°"
    elif light_obj and light_obj.approach_heading is not None:
        direction_str = f"{round(light_obj.approach_heading)}°"

    passage = models.AmbulancePassage(
        ambulance_id=op.ambulance_id,
        traffic_light_id=op.traffic_light_id,
        intersection_id=op.intersection_id,
        operation_id=op.id,
        passed_at=now,
        passage_method=method,
        passage_direction=direction_str,
        previous_signal_state=op.previous_signal_state,
        emergency_started_at=op.activated_at or op.started_at,
        emergency_ended_at=now,
        confirmed=True,
    )
    db.add(passage)
    db.flush()

    light_count = (
        db.query(models.AmbulancePassage)
        .filter(models.AmbulancePassage.traffic_light_id == op.traffic_light_id)
        .count()
    )
    inter_count = (
        db.query(models.AmbulancePassage)
        .filter(models.AmbulancePassage.intersection_id == op.intersection_id)
        .count()
        if op.intersection_id
        else 0
    )

    events.append(
        {
            "type": "ambulance_passage_recorded",
            "passage_id": passage.id,
            "ambulance_id": op.ambulance_id,
            "tracker_id": amb_obj.tracker_id if amb_obj else None,
            "traffic_light_id": op.traffic_light_id,
            "intersection_id": op.intersection_id,
            "operation_id": op.id,
            "passage_method": method,
            "passage_direction": direction_str,
            "previous_signal_state": op.previous_signal_state,
            "emergency_started_at": (
                passage.emergency_started_at.isoformat() if passage.emergency_started_at else None
            ),
            "emergency_ended_at": (
                passage.emergency_ended_at.isoformat() if passage.emergency_ended_at else None
            ),
            "confirmed": True,
            "passed_at": now.isoformat(),
            "light_passage_count": light_count,
            "intersection_passage_count": inter_count,
        }
    )
    return passage


# ============================================================
# 3b. Emergency Lifecycle, Passage Confirmation & Timing Helpers
# ============================================================
def _operation_anchor(op: models.EmergencyOperation) -> datetime:
    return op.activated_at or op.started_at or models.utcnow()


def _max_operation_expiry(op: models.EmergencyOperation) -> datetime:
    return _operation_anchor(op) + timedelta(seconds=settings.MAX_EMERGENCY_OPERATION_SECONDS)


def _has_recent_passage(
    db: Session, ambulance_id: int, traffic_light_id: Optional[int], now: datetime
) -> bool:
    if traffic_light_id is None:
        return False
    cutoff = now - timedelta(seconds=settings.REAPPROACH_COOLDOWN_SECONDS)
    return (
        db.query(models.AmbulancePassage.id)
        .filter(
            models.AmbulancePassage.ambulance_id == ambulance_id,
            models.AmbulancePassage.traffic_light_id == traffic_light_id,
            models.AmbulancePassage.passed_at >= cutoff,
        )
        .first()
        is not None
    )


def _passage_bearing_ok(
    ambulance: models.Ambulance, light: models.TrafficLight
) -> bool:
    """
    True when the ambulance is on the downstream side of the light: the bearing from the
    light to the ambulance aligns with the direction of travel through the intersection.
    This prevents a vehicle that turned back before crossing from being counted as passed.
    """
    travel_heading = (
        light.approach_heading
        if light.approach_heading is not None
        else ambulance.heading
    )
    if travel_heading is None:
        return True
    to_ambulance = bearing_degrees(
        light.latitude, light.longitude, ambulance.latitude, ambulance.longitude
    )
    return (
        angle_diff_degrees(to_ambulance, travel_heading)
        <= settings.PASSAGE_BEARING_TOLERANCE_DEGREES
    )


def _is_op_entered(op: models.EmergencyOperation) -> bool:
    return (
        op.entered_intersection_at is not None
        or op.status == "entered_intersection"
    )


def _refresh_operation_expiry(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    op: models.EmergencyOperation,
    desired_expiry: datetime,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
    reason: str = "override_extended",
) -> bool:
    """Extend (never shorten) an operation's override, capped by the absolute maximum."""
    hard_cap = _max_operation_expiry(op)
    target_expiry = min(desired_expiry, hard_cap)
    current = op.override_expires_at
    if current is not None and current >= target_expiry:
        return False

    op.override_expires_at = target_expiry
    op.last_confirmed_at = now
    for member in members:
        if member.override_expires_at is None or member.override_expires_at < target_expiry:
            member.override_expires_at = target_expiry
            member.updated_at = now

    events.append(
        {
            "type": "emergency_operation_updated",
            "operation_id": op.id,
            "ambulance_id": op.ambulance_id,
            "intersection_id": intersection.id,
            "traffic_light_id": op.traffic_light_id,
            "status": op.status,
            "previous_status": op.status,
            "override_expires_at": target_expiry.isoformat(),
            "phase_start_time": (op.activated_at or now).isoformat(),
            "phase_end_time": target_expiry.isoformat(),
            "remaining_seconds": max(0, int((target_expiry - now).total_seconds() + 0.99)),
            "next_phase": "yellow",
            "reason": reason,
        }
    )
    _publish_intersection_timing(intersection, members, db, now, events, reason, op)
    return True


def _publish_intersection_timing(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
    reason: str,
    op: Optional[models.EmergencyOperation] = None,
) -> None:
    """Emit a real-time timing update for every light whose schedule changed."""
    links = _get_links_by_light(intersection.id, db)
    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == intersection.id)
        .first()
    )
    for member in members:
        timing = compute_light_timing(member, intersection, members, links, crossing, now)
        events.append(
            {
                "type": "light_timing_updated",
                "light_id": member.id,
                "id": member.id,
                "traffic_light_id": member.id,
                "name": member.name,
                "intersection_id": intersection.id,
                "operation_id": op.id if op else None,
                "ambulance_id": op.ambulance_id if op else member.controlled_by_ambulance_id,
                "current_state": member.current_state,
                "state": member.current_state,
                "is_emergency": member.is_emergency_override,
                "control_mode": timing["control_mode"],
                "green_seconds": member.current_green_seconds,
                "phase_start_time": timing["phase_started_at"].isoformat(),
                "phase_started_at": timing["phase_started_at"].isoformat(),
                "phase_end_time": (
                    timing["phase_ends_at"].isoformat() if timing["phase_ends_at"] else None
                ),
                "phase_ends_at": (
                    timing["phase_ends_at"].isoformat() if timing["phase_ends_at"] else None
                ),
                "remaining_seconds": timing["remaining_seconds"],
                "next_state": timing["next_state"],
                "next_phase": timing["next_state"],
                "next_phase_duration_seconds": timing["next_phase_duration_seconds"],
                "reason": reason,
                "updated_at": now.isoformat(),
            }
        )


def _mark_entered_intersection(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    op: models.EmergencyOperation,
    light: models.TrafficLight,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> None:
    if _is_op_entered(op):
        return
    op.entered_intersection_at = now
    op.status = "entered_intersection"
    op.last_confirmed_at = now
    hold_expiry = min(
        now + timedelta(seconds=settings.EMERGENCY_HOLD_SECONDS),
        _max_operation_expiry(op),
    )
    _refresh_operation_expiry(
        intersection, members, op, hold_expiry, db, now, events, reason="intersection_entered"
    )
    events.append(
        {
            "type": "ambulance_entered_intersection",
            "operation_id": op.id,
            "ambulance_id": op.ambulance_id,
            "intersection_id": intersection.id,
            "traffic_light_id": light.id,
            "current_state": light.current_state,
            "previous_state": light.current_state,
            "status": op.status,
            "entered_intersection_at": now.isoformat(),
            "phase_start_time": (op.activated_at or now).isoformat(),
            "phase_end_time": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "remaining_seconds": (
                max(0, int((op.override_expires_at - now).total_seconds() + 0.99))
                if op.override_expires_at
                else None
            ),
            "next_phase": "green",
            "reason": "confirmed_intersection_entry",
        }
    )


def _confirm_passage(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    op: models.EmergencyOperation,
    light: models.TrafficLight,
    ambulance: models.Ambulance,
    distance: float,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> Optional[str]:
    """
    Confirm passage strictly from observed entry + downstream exit. Returns the passage
    method when confirmed, otherwise None (no fake passages, no timeout-based completion).
    """
    # Only an operation that was actually granted priority can be considered "entered".
    if not (
        op.status in ENGAGED_OPERATION_STATUSES
        or op.status == "clearing"
        or op.activated_at is not None
    ):
        return None

    previous_distance = op.last_distance_meters
    if op.min_distance_meters is None or distance < op.min_distance_meters:
        op.min_distance_meters = distance
    op.last_distance_meters = distance
    op.last_confirmed_at = now

    entered = _is_op_entered(op)
    if not entered and distance <= settings.INTERSECTION_ENTRY_RADIUS_METERS:
        _mark_entered_intersection(intersection, members, op, light, db, now, events)
        entered = True

    approach_evidence = (
        entered
        or (
            op.min_distance_meters is not None
            and op.min_distance_meters <= settings.PASSAGE_CONFIRM_RADIUS_METERS
        )
    )
    if not approach_evidence:
        return None

    if distance < settings.INTERSECTION_EXIT_RADIUS_METERS:
        return None
    if not _passage_bearing_ok(ambulance, light):
        return None

    moving_away = previous_distance is None or distance > previous_distance
    if not moving_away and distance < settings.INTERSECTION_EXIT_RADIUS_METERS * 1.5:
        return None

    return "geofence_entry_exit" if entered else "geofence_approach_exit"


# ============================================================
# 4. Pedestrian Priority & Intersection State Machine
# ============================================================
def _get_or_create_crossing(
    intersection: models.Intersection, db: Session
) -> models.PedestrianCrossing:
    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == intersection.id)
        .first()
    )
    if crossing:
        return crossing
    crossing = models.PedestrianCrossing(
        intersection_id=intersection.id,
        name=f"Crosswalk - {intersection.name}",
        pedestrian_state="DONT_WALK",
        pedestrian_phase_seconds=settings.PEDESTRIAN_PHASE_SECONDS,
        cooldown_seconds=settings.PEDESTRIAN_COOLDOWN_SECONDS,
    )
    db.add(crossing)
    db.flush()
    return crossing


def _set_pedestrian_state(
    crossing: models.PedestrianCrossing,
    new_state: str,
    intersection: models.Intersection,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
    phase_seconds: Optional[int] = None,
) -> None:
    prev = crossing.pedestrian_state
    crossing.pedestrian_state = new_state
    crossing.updated_at = now
    if new_state == "WALK":
        dur = phase_seconds or crossing.pedestrian_phase_seconds or settings.PEDESTRIAN_PHASE_SECONDS
        dur = max(settings.PEDESTRIAN_MIN_SECONDS, min(dur, settings.PEDESTRIAN_MAX_SECONDS))
        crossing.phase_started_at = now
        crossing.phase_ends_at = now + timedelta(seconds=dur)
        crossing.last_pedestrian_phase_at = now
    elif new_state == "CLEARANCE":
        crossing.phase_started_at = now
        crossing.phase_ends_at = now + timedelta(seconds=settings.PEDESTRIAN_CLEARANCE_SECONDS)
    else:  # DONT_WALK
        crossing.phase_ends_at = None

    if prev != new_state:
        events.append(
            {
                "type": "pedestrian_phase_changed",
                "crossing_id": crossing.id,
                "intersection_id": intersection.id,
                "previous_state": prev,
                "pedestrian_state": new_state,
                "waiting_count": crossing.waiting_count,
                "pedestrians_present": crossing.pedestrians_present,
                "phase_started_at": (
                    crossing.phase_started_at.isoformat() if crossing.phase_started_at else None
                ),
                "phase_ends_at": (
                    crossing.phase_ends_at.isoformat() if crossing.phase_ends_at else None
                ),
            }
        )


def _intersection_has_low_vehicle_traffic(
    intersection_id: int, db: Session, now: datetime
) -> bool:
    roads = (
        db.query(models.Road)
        .filter(models.Road.intersection_id == intersection_id)
        .all()
    )
    if not roads:
        # Also inspect traffic_lights attached to this intersection
        links = _get_links_by_light(intersection_id, db)
        lights = (
            db.query(models.TrafficLight)
            .filter(models.TrafficLight.id.in_(list(links.keys())))
            .all()
            if links
            else []
        )
        return all(l.congestion_level == "low" for l in lights)

    for r in roads:
        if r.is_standstill or r.congestion_level not in ("low",):
            return False
        if (
            r.last_observation_at is not None
            and (now - r.last_observation_at).total_seconds() <= settings.CONGESTION_STALE_SECONDS
            and r.vehicle_count is not None
            and r.vehicle_count > settings.PEDESTRIAN_MAX_VEHICLE_COUNT
        ):
            return False
    return True


def _should_trigger_pedestrian_priority(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    crossing: Optional[models.PedestrianCrossing],
    db: Session,
    now: datetime,
) -> bool:
    if crossing is None or not crossing.pedestrians_present:
        return False
    if crossing.pedestrian_state != "DONT_WALK":
        return False
    if intersection.is_emergency_mode or intersection.phase_state != "normal":
        return False

    # Stale pedestrian observation fallback
    if (
        crossing.last_observation_at is None
        or (now - crossing.last_observation_at).total_seconds() > settings.PEDESTRIAN_STALE_SECONDS
    ):
        return False

    if (
        crossing.waiting_count is not None
        and crossing.waiting_count < settings.PEDESTRIAN_MIN_WAITING_COUNT
    ):
        return False

    # Prevent vehicle starvation / repeated extensions via cooldown
    cooldown = crossing.cooldown_seconds or settings.PEDESTRIAN_COOLDOWN_SECONDS
    if (
        crossing.last_pedestrian_phase_at is not None
        and (now - crossing.last_pedestrian_phase_at).total_seconds() < cooldown
    ):
        return False

    # Ensure active vehicle green ran at least MIN_VEHICLE_GREEN_BEFORE_PED_SECONDS
    active_green = next((m for m in members if m.current_state == "green"), None)
    if active_green is not None:
        entered = active_green.state_entered_at or active_green.updated_at or now
        if (now - entered).total_seconds() < settings.MIN_VEHICLE_GREEN_BEFORE_PED_SECONDS:
            return False

    # Require no open emergency ops on this intersection
    open_ops = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
        )
        .count()
    )
    if open_ops > 0:
        return False

    return _intersection_has_low_vehicle_traffic(intersection.id, db, now)


def _activate_pedestrian_walk(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    crossing: models.PedestrianCrossing,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> None:
    """Safely activate pedestrian WALK only when ALL vehicle lights are RED."""
    for m in members:
        if m.current_state != "red":
            _record_signal_change(
                m, "red", "safety_interlock", db, now, events, intersection=intersection
            )
        m.pedestrian_override = True
        m.is_emergency_override = False
        m.updated_at = now

    dur = max(
        settings.PEDESTRIAN_MIN_SECONDS,
        min(crossing.pedestrian_phase_seconds, settings.PEDESTRIAN_MAX_SECONDS),
    )
    intersection.phase_state = "pedestrian"
    intersection.phase_started_at = now
    intersection.clearance_ends_at = now + timedelta(seconds=dur)
    intersection.updated_at = now

    _set_pedestrian_state(crossing, "WALK", intersection, db, now, events, phase_seconds=dur)


def _is_ambulance_moving_away(
    amb: models.Ambulance, light: models.TrafficLight, dist_meters: float
) -> bool:
    if amb.speed_kmh is None or amb.speed_kmh <= 5.0 or amb.heading is None or dist_meters <= 25.0:
        return False
    to_light = bearing_degrees(amb.latitude, amb.longitude, light.latitude, light.longitude)
    return angle_diff_degrees(amb.heading, to_light) > 95.0


def _start_yellow_clearance(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    target_light_id: Optional[int],
    is_emergency: bool,
    reason: str,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
    ambulance_id: Optional[int] = None,
    operation_id: Optional[int] = None,
) -> bool:
    green_lights = [m for m in members if m.current_state == "green"]
    yellow_lights = [m for m in members if m.current_state == "yellow"]

    if not green_lights and not yellow_lights:
        return False

    for gl in green_lights:
        _record_signal_change(
            gl,
            "yellow",
            reason,
            db,
            now,
            events,
            intersection=intersection,
            ambulance_id=ambulance_id or gl.controlled_by_ambulance_id,
            operation_id=operation_id,
        )

    if intersection.phase_state != "yellow_clearance":
        intersection.phase_state = "yellow_clearance"
        intersection.phase_started_at = now
        intersection.clearance_ends_at = now + timedelta(
            seconds=settings.YELLOW_CLEARANCE_SECONDS
        )
    intersection.target_light_id = target_light_id
    intersection.is_emergency_mode = is_emergency
    intersection.updated_at = now
    return True


def _activate_emergency_green(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    op: models.EmergencyOperation,
    smart_time: int,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> None:
    target = next((m for m in members if m.id == op.traffic_light_id), None)
    if not target:
        return

    links = _get_links_by_light(intersection.id, db)

    # Ensure pedestrian crossing is DONT_WALK
    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == intersection.id)
        .first()
    )
    if crossing and crossing.pedestrian_state != "DONT_WALK":
        _set_pedestrian_state(crossing, "DONT_WALK", intersection, db, now, events)

    # Activate target AND any explicitly non-conflicting same-group lights; force conflicting lights RED
    for m in members:
        m.pedestrian_override = False
        conflicting = _are_lights_conflicting(target.id, m.id, intersection.id, links, db)
        if m.id == target.id or not conflicting:
            m.is_emergency_override = True
            m.controlled_by_ambulance_id = op.ambulance_id
            m.current_green_seconds = smart_time
            m.override_expires_at = op.override_expires_at
            _record_signal_change(
                m,
                "green",
                "emergency_override",
                db,
                now,
                events,
                intersection=intersection,
                ambulance_id=op.ambulance_id,
                operation_id=op.id,
            )
        else:
            if m.current_state != "red":
                logger.error(
                    "Safety demotion of conflicting light %s (%s -> red) on intersection %s",
                    m.id,
                    m.current_state,
                    intersection.id,
                )
                _record_signal_change(
                    m,
                    "red",
                    "safety_interlock",
                    db,
                    now,
                    events,
                    intersection=intersection,
                    ambulance_id=op.ambulance_id,
                    operation_id=op.id,
                )
            m.is_emergency_override = True
            m.controlled_by_ambulance_id = None
            m.override_expires_at = op.override_expires_at
            m.updated_at = now

    op.status = "active"
    if op.activated_at is None:
        op.activated_at = now
    op.last_confirmed_at = now
    hard_cap = _max_operation_expiry(op)
    if op.override_expires_at is None or op.override_expires_at > hard_cap:
        op.override_expires_at = hard_cap

    intersection.is_emergency_mode = True
    intersection.phase_state = "emergency"
    intersection.active_light_id = target.id
    intersection.target_light_id = None
    intersection.phase_started_at = now
    intersection.clearance_ends_at = None
    intersection.updated_at = now

    events.append(
        {
            "type": "emergency_green_activated",
            "operation_id": op.id,
            "ambulance_id": op.ambulance_id,
            "intersection_id": intersection.id,
            "traffic_light_id": target.id,
            "current_state": "green",
            "previous_state": target.current_state,
            "status": op.status,
            "phase_start_time": now.isoformat(),
            "phase_end_time": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "remaining_seconds": (
                max(0, int((op.override_expires_at - now).total_seconds() + 0.99))
                if op.override_expires_at
                else None
            ),
            "next_phase": "yellow",
            "reason": "emergency_override",
        }
    )
    events.append(
        {
            "type": "emergency_operation_updated",
            "operation_id": op.id,
            "ambulance_id": op.ambulance_id,
            "intersection_id": intersection.id,
            "traffic_light_id": target.id,
            "status": op.status,
            "previous_status": "clearing",
            "override_expires_at": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "phase_start_time": now.isoformat(),
            "phase_end_time": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "remaining_seconds": (
                max(0, int((op.override_expires_at - now).total_seconds() + 0.99))
                if op.override_expires_at
                else None
            ),
            "next_phase": "yellow",
            "reason": "emergency_green_activated",
        }
    )


def _select_next_pending_operation(
    intersection_id: int, db: Session
) -> Optional[models.EmergencyOperation]:
    return (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.intersection_id == intersection_id,
            models.EmergencyOperation.status.in_(["pending", "clearing", "queued"]),
        )
        .order_by(
            models.EmergencyOperation.priority.desc(),
            models.EmergencyOperation.started_at.asc(),
        )
        .first()
    )


def _reconcile_intersection_after_op_end(
    intersection: models.Intersection,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> None:
    members = _get_intersection_lights(intersection, db)
    if not members:
        return

    active_ops = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.status.in_(ENGAGED_OPERATION_STATUSES),
        )
        .order_by(
            models.EmergencyOperation.priority.desc(),
            models.EmergencyOperation.started_at.asc(),
        )
        .all()
    )

    if active_ops:
        primary = active_ops[0]
        active_light = next((m for m in members if m.id == primary.traffic_light_id), None)
        if active_light:
            max_exp = max(
                (o.override_expires_at for o in active_ops if o.override_expires_at),
                default=primary.override_expires_at,
            )
            active_light.controlled_by_ambulance_id = primary.ambulance_id
            active_light.override_expires_at = max_exp
        return

    next_pending = _select_next_pending_operation(intersection.id, db)
    target_id = next_pending.traffic_light_id if next_pending else None
    keep_emergency = next_pending is not None

    if any(m.current_state == "green" for m in members):
        _start_yellow_clearance(
            intersection,
            members,
            target_light_id=target_id,
            is_emergency=keep_emergency,
            reason="emergency_reset" if not keep_emergency else "clearance",
            db=db,
            now=now,
            events=events,
        )
        return

    if intersection.phase_state in ("yellow_clearance", "all_red", "pedestrian", "ped_clearance"):
        intersection.target_light_id = target_id
        intersection.is_emergency_mode = keep_emergency
        intersection.updated_at = now
        return

    if next_pending:
        next_pending.status = "clearing"
        smart_time = settings.MAX_EMERGENCY_GREEN_SECONDS
        if next_pending.override_expires_at:
            remaining = int((next_pending.override_expires_at - now).total_seconds())
            smart_time = max(30, min(remaining, settings.MAX_EMERGENCY_GREEN_SECONDS))
        _activate_emergency_green(
            intersection, members, next_pending, smart_time, db, now, events
        )
    else:
        _restore_normal_cycle(intersection, members, db, now, events)


def _restore_normal_cycle(
    intersection: models.Intersection,
    members: list[models.TrafficLight],
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> None:
    # Never let the normal cycle overwrite an active emergency operation.
    engaged = (
        db.query(models.EmergencyOperation.id)
        .filter(
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.status.in_(ENGAGED_OPERATION_STATUSES),
        )
        .first()
    )
    if engaged is not None:
        return

    links = _get_links_by_light(intersection.id, db)
    for m in members:
        m.is_emergency_override = False
        m.pedestrian_override = False
        m.controlled_by_ambulance_id = None
        m.override_expires_at = None
        m.updated_at = now

    crossing = (
        db.query(models.PedestrianCrossing)
        .filter(models.PedestrianCrossing.intersection_id == intersection.id)
        .first()
    )
    if crossing and crossing.pedestrian_state != "DONT_WALK":
        _set_pedestrian_state(crossing, "DONT_WALK", intersection, db, now, events)

    intersection.is_emergency_mode = False
    intersection.phase_state = "normal"
    intersection.clearance_ends_at = None
    intersection.phase_started_at = now
    intersection.updated_at = now

    if not members:
        return

    next_ids = _next_normal_phase_light_ids(intersection, members, links)
    primary_next_id = next_ids[0] if next_ids else members[0].id

    for m in members:
        if m.id in next_ids:
            _adjust_single_light_normal_timing(m)
            _record_signal_change(
                m,
                "green",
                "normal_cycle",
                db,
                now,
                events,
                intersection=intersection,
            )
        elif m.current_state != "red":
            _record_signal_change(
                m,
                "red",
                "emergency_reset",
                db,
                now,
                events,
                intersection=intersection,
            )

    intersection.active_light_id = primary_next_id
    intersection.target_light_id = None


def _adjust_single_light_normal_timing(light: models.TrafficLight) -> None:
    if light.congestion_level in ("high", "standstill"):
        light.current_green_seconds = 120
    elif light.congestion_level == "medium":
        light.current_green_seconds = 90
    else:
        light.current_green_seconds = get_green_time_by_hour(light)


def _request_intersection_light(
    ambulance: models.Ambulance,
    target_light: models.TrafficLight,
    smart_time: int,
    distance: float,
    db: Session,
    now: datetime,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    intersection, members = _get_or_create_intersection_for_light(target_light, db)
    links = _get_links_by_light(intersection.id, db)
    expires_at = now + timedelta(
        seconds=min(smart_time, settings.MAX_EMERGENCY_GREEN_SECONDS)
    )
    priority = ambulance.priority or 1

    # A vehicle that already crossed this light must not immediately re-trigger an override.
    if _has_recent_passage(db, ambulance.id, target_light.id, now) and not (
        distance <= settings.INTERSECTION_ENTRY_RADIUS_METERS
    ):
        return {
            "opened_light": None,
            "opened_light_id": None,
            "intersection_id": intersection.id,
            "closed_lights": [],
            "closed_light_ids": [],
            "green_seconds": 0,
            "distance_meters": round(distance),
            "mode": "passed_cooldown",
            "operation_id": None,
            "operation_status": None,
        }

    existing_same_amb = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.ambulance_id == ambulance.id,
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.traffic_light_id == target_light.id,
            models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
        )
        .first()
    )

    if existing_same_amb:
        existing_same_amb.last_confirmed_at = now
        existing_same_amb.priority = max(existing_same_amb.priority, priority)
        _refresh_operation_expiry(
            intersection,
            members,
            existing_same_amb,
            expires_at,
            db,
            now,
            events,
            reason="override_extended",
        )
        if (
            existing_same_amb.status in ENGAGED_OPERATION_STATUSES
            and target_light.current_state == "green"
        ):
            target_light.current_green_seconds = max(
                target_light.current_green_seconds, smart_time
            )
        db.flush()
        closed = [
            m
            for m in members
            if _are_lights_conflicting(target_light.id, m.id, intersection.id, links, db)
        ]
        return {
            "opened_light": target_light.name,
            "opened_light_id": target_light.id,
            "intersection_id": intersection.id,
            "closed_lights": [m.name for m in closed],
            "closed_light_ids": [m.id for m in closed],
            "green_seconds": smart_time,
            "distance_meters": round(distance),
            "mode": (
                "emergency"
                if existing_same_amb.status in ENGAGED_OPERATION_STATUSES
                else existing_same_amb.status
            ),
            "operation_id": existing_same_amb.id,
            "operation_status": existing_same_amb.status,
        }

    # Cancel any stale op by THIS same ambulance on a DIFFERENT light in the same intersection
    other_same_amb = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.ambulance_id == ambulance.id,
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.traffic_light_id != target_light.id,
            models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
        )
        .all()
    )
    for old_op in other_same_amb:
        old_op.status = "cancelled"
        old_op.ended_at = now
        old_op.end_reason = "switched_approach_light"

    other_ops = (
        db.query(models.EmergencyOperation)
        .filter(
            models.EmergencyOperation.intersection_id == intersection.id,
            models.EmergencyOperation.ambulance_id != ambulance.id,
            models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
        )
        .all()
    )

    conflicting_ops = [
        o
        for o in other_ops
        if o.traffic_light_id != target_light.id
        and _are_lights_conflicting(
            target_light.id, o.traffic_light_id, intersection.id, links, db
        )
    ]
    same_phase_ops = [o for o in other_ops if o not in conflicting_ops]

    op = models.EmergencyOperation(
        ambulance_id=ambulance.id,
        intersection_id=intersection.id,
        traffic_light_id=target_light.id,
        status="queued",
        priority=priority,
        started_at=now,
        override_expires_at=expires_at,
        last_confirmed_at=now,
        previous_signal_state=target_light.current_state,
        min_distance_meters=distance,
        last_distance_meters=distance,
    )
    try:
        with db.begin_nested():
            db.add(op)
            db.flush()
    except IntegrityError:
        # Another process opened an operation for this ambulance/light first.
        existing = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.ambulance_id == ambulance.id,
                models.EmergencyOperation.intersection_id == intersection.id,
                models.EmergencyOperation.traffic_light_id == target_light.id,
                models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
            )
            .first()
        )
        if existing is None:
            raise
        _refresh_operation_expiry(
            intersection, members, existing, expires_at, db, now, events, reason="override_extended"
        )
        return {
            "opened_light": target_light.name,
            "opened_light_id": target_light.id,
            "intersection_id": intersection.id,
            "closed_lights": [],
            "closed_light_ids": [],
            "green_seconds": smart_time,
            "distance_meters": round(distance),
            "mode": existing.status,
            "operation_id": existing.id,
            "operation_status": existing.status,
        }

    if same_phase_ops and not conflicting_ops:
        if target_light.current_state == "green":
            op.status = "active"
            op.activated_at = now
            if (
                target_light.override_expires_at is None
                or expires_at > target_light.override_expires_at
            ):
                target_light.override_expires_at = expires_at
                target_light.current_green_seconds = max(
                    target_light.current_green_seconds, smart_time
                )
        else:
            op.status = "clearing"
    elif conflicting_ops:
        highest_other_priority = max(o.priority for o in conflicting_ops)
        occupied = any(o.status == "entered_intersection" for o in conflicting_ops)
        if occupied:
            # A vehicle is already inside the intersection: never preempt it.
            op.status = "queued"
        elif priority > highest_other_priority:
            for co in conflicting_ops:
                if co.status in ENGAGED_OPERATION_STATUSES:
                    co.status = "queued"
                    co.override_expires_at = now
            op.status = "clearing"
            started = _start_yellow_clearance(
                intersection,
                members,
                target_light_id=target_light.id,
                is_emergency=True,
                reason="clearance",
                db=db,
                now=now,
                events=events,
                ambulance_id=ambulance.id,
                operation_id=op.id,
            )
            if not started and intersection.phase_state != "all_red":
                _activate_emergency_green(
                    intersection, members, op, smart_time, db, now, events
                )
        else:
            op.status = "queued"
    else:
        # Check whether pedestrian crossing is currently active -> NEVER cut off unsafe active crossing!
        crossing = (
            db.query(models.PedestrianCrossing)
            .filter(models.PedestrianCrossing.intersection_id == intersection.id)
            .first()
        )
        if crossing and crossing.pedestrian_state == "WALK":
            op.status = "clearing"
            intersection.is_emergency_mode = True
            intersection.target_light_id = target_light.id
            intersection.phase_state = "ped_clearance"
            intersection.clearance_ends_at = now + timedelta(
                seconds=settings.PEDESTRIAN_CLEARANCE_SECONDS
            )
            _set_pedestrian_state(crossing, "CLEARANCE", intersection, db, now, events)
        elif intersection.phase_state in ("ped_clearance",):
            op.status = "clearing"
            intersection.is_emergency_mode = True
            intersection.target_light_id = target_light.id
        else:
            other_non_red = [
                m
                for m in members
                if m.current_state != "red"
                and _are_lights_conflicting(target_light.id, m.id, intersection.id, links, db)
            ]
            if target_light.current_state == "green" and not other_non_red:
                _activate_emergency_green(
                    intersection, members, op, smart_time, db, now, events
                )
            elif other_non_red or intersection.phase_state in ("yellow_clearance", "all_red"):
                op.status = "clearing"
                for m in members:
                    m.is_emergency_override = True
                    m.override_expires_at = expires_at
                if intersection.phase_state == "all_red":
                    intersection.target_light_id = target_light.id
                    intersection.is_emergency_mode = True
                else:
                    _start_yellow_clearance(
                        intersection,
                        members,
                        target_light_id=target_light.id,
                        is_emergency=True,
                        reason="clearance",
                        db=db,
                        now=now,
                        events=events,
                        ambulance_id=ambulance.id,
                        operation_id=op.id,
                    )
            else:
                _activate_emergency_green(
                    intersection, members, op, smart_time, db, now, events
                )

    events.append(
        {
            "type": "emergency_operation_started",
            "operation_id": op.id,
            "ambulance_id": ambulance.id,
            "tracker_id": ambulance.tracker_id,
            "label": ambulance.tracker_id or f"AMB-{ambulance.id}",
            "intersection_id": intersection.id,
            "traffic_light_id": target_light.id,
            "status": op.status,
            "previous_status": None,
            "priority": op.priority,
            "started_at": op.started_at.isoformat(),
            "override_expires_at": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "phase_start_time": (
                (op.activated_at or op.started_at).isoformat() if op.started_at else None
            ),
            "phase_end_time": (
                op.override_expires_at.isoformat() if op.override_expires_at else None
            ),
            "remaining_seconds": (
                max(0, int((op.override_expires_at - now).total_seconds() + 0.99))
                if op.override_expires_at
                else None
            ),
            "next_phase": "yellow",
            "distance_meters": round(distance),
            "reason": "emergency_request",
        }
    )
    db.flush()

    closed = [
        m
        for m in members
        if _are_lights_conflicting(target_light.id, m.id, intersection.id, links, db)
    ]
    mode = "emergency" if op.status == "active" else op.status
    return {
        "opened_light": target_light.name,
        "opened_light_id": target_light.id,
        "intersection_id": intersection.id,
        "closed_lights": [m.name for m in closed],
        "closed_light_ids": [m.id for m in closed],
        "green_seconds": smart_time,
        "distance_meters": round(distance),
        "mode": mode,
        "operation_id": op.id,
        "operation_status": op.status,
    }


# ============================================================
# 5. Public Traffic Service Operations
# ============================================================
def handle_ambulance_approaching(
    ambulance_lat: float,
    ambulance_lng: float,
    speed_kmh: Optional[float],
    congestion: Optional[str],
    db: Session,
    ambulance: Optional[models.Ambulance] = None,
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []
        nearest = find_nearest_traffic_light(
            ambulance_lat,
            ambulance_lng,
            db,
            max_distance_meters=settings.APPROACH_DISTANCE_METERS,
            heading=ambulance.heading if ambulance else None,
            speed_kmh=speed_kmh,
        )
        if not nearest:
            return None, events

        distance = haversine_meters(
            ambulance_lat, ambulance_lng, nearest.latitude, nearest.longitude
        )
        smart_time = calculate_smart_green_time(
            distance, speed_kmh, congestion or nearest.congestion_level
        )

        if ambulance is None:
            # Only registered ambulances may drive the signal state machine. The previous
            # behavior mutated lights directly here, bypassing operations and audit trails.
            logger.warning(
                "Ignoring approach signal request without a registered ambulance (lat=%.6f, lng=%.6f)",
                ambulance_lat,
                ambulance_lng,
            )
            return None, events

        action = _request_intersection_light(
            ambulance, nearest, smart_time, distance, db, now, events
        )
        return action, events


def register_ambulance(
    plate: Optional[str] = None,
    lat: float = 0.0,
    lng: float = 0.0,
    road_id: Optional[int] = None,
    is_simulated: bool = False,
    db: Optional[Session] = None,
    speed_kmh: Optional[float] = None,
    heading: Optional[float] = None,
    priority: Optional[int] = None,
    detected_at: Optional[datetime] = None,
    set_en_route: bool = True,
    tracker_id: Optional[str] = None,
) -> models.Ambulance:
    if db is None:
        raise ValueError("db session is required")
    with _traffic_lock:
        now = models.utcnow()
        raw_tracker = tracker_id if tracker_id is not None else plate
        clean_tracker = raw_tracker.strip().upper() if raw_tracker else None
        amb = None
        if clean_tracker:
            amb = (
                db.query(models.Ambulance)
                .filter(models.Ambulance.tracker_id == clean_tracker)
                .first()
            )
        else:
            # No tracker/plate provided by AI: match nearest recent active ambulance within 40m
            candidates = (
                db.query(models.Ambulance)
                .filter(models.Ambulance.status.in_(["en_route", "on_scene"]))
                .all()
            )
            best_dist = 40.0
            for c in candidates:
                if (now - c.last_seen).total_seconds() <= settings.STALE_AMBULANCE_SECONDS:
                    d = haversine_meters(lat, lng, c.latitude, c.longitude)
                    if d < best_dist:
                        best_dist = d
                        amb = c

        if amb:
            amb.latitude = lat
            amb.longitude = lng
            if is_simulated:
                amb.is_simulated = True
            if road_id is not None:
                amb.road_id = road_id
            # Only overwrite speed/heading if actually provided (never replace missing with 0.0!)
            if speed_kmh is not None:
                amb.speed_kmh = speed_kmh
            if heading is not None:
                amb.heading = heading
            if priority is not None:
                amb.priority = priority
            if set_en_route:
                amb.status = "en_route"
            if detected_at is not None:
                amb.last_detected_at = detected_at
            amb.last_seen = now
        else:
            amb = models.Ambulance(
                tracker_id=clean_tracker,
                latitude=lat,
                longitude=lng,
                road_id=road_id,
                is_simulated=is_simulated,
                status="en_route" if set_en_route else "available",
                priority=priority or 1,
                speed_kmh=speed_kmh,  # None if unavailable
                heading=heading,      # None if unavailable
                last_seen=now,
                last_detected_at=detected_at,
            )
            db.add(amb)
            db.flush()
            if not amb.tracker_id:
                amb.tracker_id = f"AMB-{amb.id}"

        db.flush()
        return amb


def release_ambulance_operations(
    ambulance: models.Ambulance,
    reason: str,
    db: Session,
) -> list[dict[str, Any]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []
        ops = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.ambulance_id == ambulance.id,
                models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
            )
            .all()
        )
        if not ops:
            return events

        affected_intersections = set()
        for op in ops:
            previous_status = op.status
            # Passage is only ever recorded from confirmed geofence evidence; releasing an
            # ambulance (status change, admin action) must never fabricate a passage.
            op.status = "cancelled"
            op.ended_at = now
            op.end_reason = reason
            if op.intersection_id is not None:
                affected_intersections.add(op.intersection_id)
            events.append(
                {
                    "type": "emergency_operation_cancelled",
                    "operation_id": op.id,
                    "ambulance_id": op.ambulance_id,
                    "intersection_id": op.intersection_id,
                    "traffic_light_id": op.traffic_light_id,
                    "status": op.status,
                    "previous_status": previous_status,
                    "end_reason": reason,
                    "ended_at": now.isoformat(),
                    "next_phase": "yellow",
                }
            )

        db.flush()
        for iid in affected_intersections:
            inter = (
                db.query(models.Intersection)
                .filter(models.Intersection.id == iid)
                .first()
            )
            if inter:
                _reconcile_intersection_after_op_end(inter, db, now, events)

        return events


def on_ambulance_moved(
    ambulance: models.Ambulance, db: Session
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []

        if ambulance.status != "en_route":
            rel_events = release_ambulance_operations(
                ambulance, "ambulance_status_changed", db
            )
            return None, rel_events

        target_light = find_nearest_traffic_light(
            ambulance.latitude,
            ambulance.longitude,
            db,
            max_distance_meters=settings.APPROACH_DISTANCE_METERS,
            heading=ambulance.heading,
            speed_kmh=ambulance.speed_kmh,
        )

        my_ops = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.ambulance_id == ambulance.id,
                models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
            )
            .all()
        )

        affected_intersections = set()
        just_passed_light_ids: set[int] = set()
        for op in my_ops:
            if op.traffic_light_id is None:
                # An operation without a target light can never be "passed".
                op.status = "cancelled"
                op.ended_at = now
                op.end_reason = "missing_target_light"
                if op.intersection_id is not None:
                    affected_intersections.add(op.intersection_id)
                events.append(
                    {
                        "type": "emergency_operation_cancelled",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": None,
                        "status": op.status,
                        "end_reason": op.end_reason,
                        "ended_at": now.isoformat(),
                        "next_phase": "yellow",
                    }
                )
                continue

            op_light = (
                db.query(models.TrafficLight)
                .filter(models.TrafficLight.id == op.traffic_light_id)
                .first()
            )
            if op_light is None:
                op.status = "cancelled"
                op.ended_at = now
                op.end_reason = "traffic_light_missing"
                if op.intersection_id is not None:
                    affected_intersections.add(op.intersection_id)
                events.append(
                    {
                        "type": "emergency_operation_cancelled",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": op.traffic_light_id,
                        "status": op.status,
                        "end_reason": op.end_reason,
                        "ended_at": now.isoformat(),
                        "next_phase": "yellow",
                    }
                )
                continue

            op_intersection, op_members = _get_or_create_intersection_for_light(op_light, db)
            dist = haversine_meters(
                ambulance.latitude,
                ambulance.longitude,
                op_light.latitude,
                op_light.longitude,
            )
            previous_status = op.status
            passage_method = _confirm_passage(
                op_intersection,
                op_members,
                op,
                op_light,
                ambulance,
                dist,
                db,
                now,
                events,
            )

            if passage_method:
                op.status = "completed"
                op.ended_at = now
                op.end_reason = "passed"
                op.passed_at = now
                _record_ambulance_passage(op, passage_method, db, now, events)
                if op.intersection_id is not None:
                    affected_intersections.add(op.intersection_id)
                just_passed_light_ids.add(op.traffic_light_id)
                events.append(
                    {
                        "type": "emergency_operation_completed",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": op.traffic_light_id,
                        "status": op.status,
                        "previous_status": previous_status,
                        "passage_method": passage_method,
                        "end_reason": "passed",
                        "passed_at": now.isoformat(),
                        "ended_at": now.isoformat(),
                        "next_phase": "yellow",
                    }
                )

        db.flush()
        for iid in affected_intersections:
            inter = (
                db.query(models.Intersection)
                .filter(models.Intersection.id == iid)
                .first()
            )
            if inter:
                _reconcile_intersection_after_op_end(inter, db, now, events)

        if target_light is None:
            return None, events

        # Just passed this light: do not immediately re-open an override for it.
        if target_light.id in just_passed_light_ids:
            return None, events

        distance = haversine_meters(
            ambulance.latitude,
            ambulance.longitude,
            target_light.latitude,
            target_light.longitude,
        )
        smart_time = calculate_smart_green_time(
            distance, ambulance.speed_kmh, target_light.congestion_level
        )
        action = _request_intersection_light(
            ambulance, target_light, smart_time, distance, db, now, events
        )
        return action, events


def handle_pedestrian_observation(
    intersection_id: Optional[int],
    crossing_id: Optional[int],
    traffic_light_id: Optional[int],
    pedestrians_present: bool,
    waiting_count: Optional[int],
    crossing_occupied: Optional[bool],
    confidence: Optional[float],
    camera_id: Optional[str],
    observed_at: Optional[datetime],
    db: Session,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with _traffic_lock:
        now = models.utcnow()
        obs_time = observed_at or now
        events: list[dict[str, Any]] = []

        # Resolve intersection & crossing
        intersection = None
        crossing = None
        if crossing_id is not None:
            crossing = (
                db.query(models.PedestrianCrossing)
                .filter(models.PedestrianCrossing.id == crossing_id)
                .first()
            )
            if crossing:
                intersection = (
                    db.query(models.Intersection)
                    .filter(models.Intersection.id == crossing.intersection_id)
                    .first()
                )
        if intersection is None and intersection_id is not None:
            intersection = (
                db.query(models.Intersection)
                .filter(models.Intersection.id == intersection_id)
                .first()
            )
        if intersection is None and traffic_light_id is not None:
            light = (
                db.query(models.TrafficLight)
                .filter(models.TrafficLight.id == traffic_light_id)
                .first()
            )
            if light:
                intersection, _ = _get_or_create_intersection_for_light(light, db)

        if intersection is None:
            raise ValueError("Target intersection/crossing not found")

        if crossing is None:
            crossing = _get_or_create_crossing(intersection, db)

        # Ignore stale observation for triggering, still log observation
        is_stale = (now - obs_time).total_seconds() > settings.PEDESTRIAN_STALE_SECONDS
        db.add(
            models.PedestrianObservation(
                intersection_id=intersection.id,
                crossing_id=crossing.id,
                camera_id=camera_id,
                pedestrians_present=pedestrians_present,
                waiting_count=waiting_count,
                crossing_occupied=crossing_occupied,
                confidence=confidence,
                observed_at=obs_time,
                created_at=now,
            )
        )

        if not is_stale:
            crossing.pedestrians_present = pedestrians_present
            crossing.waiting_count = waiting_count
            crossing.crossing_occupied = crossing_occupied
            crossing.last_observation_at = obs_time
            crossing.updated_at = now

        activated = False
        members = _get_intersection_lights(intersection, db)
        if not is_stale and _should_trigger_pedestrian_priority(
            intersection, members, crossing, db, now
        ):
            # Safely start yellow -> all_red -> pedestrian phase
            if any(m.current_state in ("green", "yellow") for m in members):
                _start_yellow_clearance(
                    intersection,
                    members,
                    target_light_id=-crossing.id,  # sentinel indicating pedestrian target
                    is_emergency=False,
                    reason="pedestrian_clearance",
                    db=db,
                    now=now,
                    events=events,
                )
            else:
                _activate_pedestrian_walk(intersection, members, crossing, db, now, events)
            activated = True

        events.append(
            {
                "type": "pedestrian_observation",
                "crossing_id": crossing.id,
                "intersection_id": intersection.id,
                "pedestrians_present": crossing.pedestrians_present,
                "waiting_count": crossing.waiting_count,
                "crossing_occupied": crossing.crossing_occupied,
                "pedestrian_state": crossing.pedestrian_state,
                "observed_at": obs_time.isoformat(),
            }
        )
        db.flush()
        return (
            {
                "status": "stale_ignored" if is_stale else "success",
                "intersection_id": intersection.id,
                "crossing_id": crossing.id,
                "pedestrian_state": crossing.pedestrian_state,
                "pedestrian_phase_seconds": crossing.pedestrian_phase_seconds,
                "activated_priority": activated,
                "message": "Pedestrian observation stale" if is_stale else "Observation recorded",
            },
            events,
        )


def tick_traffic_lights(db: Session) -> list[dict[str, Any]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []

        # Link any unlinked TrafficLights into Intersections
        all_lights = db.query(models.TrafficLight).order_by(models.TrafficLight.id).all()
        linked_ids = {
            row[0] for row in db.query(models.IntersectionLight.traffic_light_id).all()
        }
        for light in all_lights:
            if light.id not in linked_ids:
                _get_or_create_intersection_for_light(light, db)
                linked_ids = {
                    row[0] for row in db.query(models.IntersectionLight.traffic_light_id).all()
                }

        # 1. Mark stale road congestion observations as unknown
        stale_roads = (
            db.query(models.Road)
            .filter(
                models.Road.last_observation_at.isnot(None),
                models.Road.congestion_level != "unknown",
            )
            .all()
        )
        for road in stale_roads:
            if (now - road.last_observation_at).total_seconds() > settings.CONGESTION_STALE_SECONDS:
                road.congestion_level = "unknown"
                road.is_standstill = False
                road.updated_at = now
                events.append(
                    {
                        "type": "road_congestion_updated",
                        "road_id": road.id,
                        "name": road.name,
                        "congestion_level": "unknown",
                        "color": "gray",
                        "vehicle_count": road.vehicle_count,
                        "is_standstill": False,
                        "is_stale": True,
                        "updated_at": now.isoformat(),
                    }
                )

        # 2. Expire timed-out / lost emergency operations (NEVER marks as passed!)
        open_ops = (
            db.query(models.EmergencyOperation)
            .filter(models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES))
            .all()
        )
        affected_intersections = set()
        for op in open_ops:
            amb = (
                db.query(models.Ambulance)
                .filter(models.Ambulance.id == op.ambulance_id)
                .first()
            )
            hard_cap = _max_operation_expiry(op)
            expire_reason = None
            entered = _is_op_entered(op)

            if now >= hard_cap:
                expire_reason = "max_duration_exceeded"
            elif amb is None or amb.status != "en_route":
                expire_reason = "ambulance_unavailable"
            else:
                last_seen = amb.last_seen or now
                stale_for = (now - last_seen).total_seconds()
                if entered:
                    confirmed = op.last_confirmed_at or last_seen
                    hold_until = min(
                        confirmed + timedelta(seconds=settings.EMERGENCY_HOLD_SECONDS),
                        hard_cap,
                    )
                    if now >= hold_until:
                        expire_reason = "lost_after_entry"
                    else:
                        # Hold green while the vehicle is inside/crossing, capped by hard cap.
                        op_light = (
                            db.query(models.TrafficLight)
                            .filter(models.TrafficLight.id == op.traffic_light_id)
                            .first()
                        )
                        if op_light is not None:
                            hold_inter, hold_members = _get_or_create_intersection_for_light(
                                op_light, db
                            )
                            _refresh_operation_expiry(
                                hold_inter,
                                hold_members,
                                op,
                                hold_until,
                                db,
                                now,
                                events,
                                reason="intersection_hold",
                            )
                elif op.override_expires_at and now >= op.override_expires_at:
                    expire_reason = "override_timeout"
                elif stale_for > (
                    settings.STALE_AMBULANCE_SECONDS + settings.EMERGENCY_LOST_GRACE_SECONDS
                ):
                    expire_reason = "stale_detection"

            if expire_reason:
                op.status = "expired"
                op.ended_at = now
                op.end_reason = expire_reason
                if op.intersection_id is not None:
                    affected_intersections.add(op.intersection_id)
                events.append(
                    {
                        "type": "emergency_operation_expired",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": op.traffic_light_id,
                        "status": op.status,
                        "previous_status": (
                            "entered_intersection" if entered else "active"
                        ),
                        "end_reason": expire_reason,
                        "ended_at": now.isoformat(),
                        "next_phase": "yellow",
                        "reason": expire_reason,
                    }
                )
                events.append(
                    {
                        "type": "emergency_operation_completed",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": op.traffic_light_id,
                        "status": op.status,
                        "end_reason": expire_reason,
                        "ended_at": now.isoformat(),
                    }
                )

        db.flush()
        for iid in affected_intersections:
            inter = (
                db.query(models.Intersection)
                .filter(models.Intersection.id == iid)
                .first()
            )
            if inter:
                _reconcile_intersection_after_op_end(inter, db, now, events)

        # 3. Advance every intersection state machine
        intersections = db.query(models.Intersection).order_by(models.Intersection.id).all()
        for inter in intersections:
            members = _get_intersection_lights(inter, db)
            if not members:
                continue
            links = _get_links_by_light(inter.id, db)
            crossing = (
                db.query(models.PedestrianCrossing)
                .filter(models.PedestrianCrossing.intersection_id == inter.id)
                .first()
            )

            if inter.phase_state == "yellow_clearance":
                if inter.clearance_ends_at and now >= inter.clearance_ends_at:
                    for m in members:
                        if m.current_state != "red":
                            _record_signal_change(
                                m, "red", "clearance", db, now, events, intersection=inter
                            )
                    inter.phase_state = "all_red"
                    inter.phase_started_at = now
                    inter.clearance_ends_at = now + timedelta(
                        seconds=settings.ALL_RED_CLEARANCE_SECONDS
                    )
                    inter.updated_at = now

            elif inter.phase_state == "all_red":
                if inter.clearance_ends_at and now >= inter.clearance_ends_at:
                    next_op = _select_next_pending_operation(inter.id, db)
                    if next_op:
                        amb = (
                            db.query(models.Ambulance)
                            .filter(models.Ambulance.id == next_op.ambulance_id)
                            .first()
                        )
                        target = next(
                            (m for m in members if m.id == next_op.traffic_light_id), None
                        )
                        if amb and target:
                            dist = haversine_meters(
                                amb.latitude, amb.longitude, target.latitude, target.longitude
                            )
                            smart_time = calculate_smart_green_time(
                                dist, amb.speed_kmh, target.congestion_level
                            )
                        else:
                            smart_time = settings.MAX_EMERGENCY_GREEN_SECONDS
                        _activate_emergency_green(
                            inter, members, next_op, smart_time, db, now, events
                        )
                    elif inter.target_light_id and inter.target_light_id < 0 and crossing:
                        inter.target_light_id = None
                        _activate_pedestrian_walk(inter, members, crossing, db, now, events)
                    else:
                        _restore_normal_cycle(inter, members, db, now, events)

            elif inter.phase_state == "pedestrian":
                if inter.clearance_ends_at and now >= inter.clearance_ends_at:
                    # End WALK cleanly via clearance -> all_red -> normal/emergency
                    if crossing:
                        _set_pedestrian_state(crossing, "DONT_WALK", inter, db, now, events)
                    inter.phase_state = "all_red"
                    inter.phase_started_at = now
                    inter.clearance_ends_at = now + timedelta(
                        seconds=settings.ALL_RED_CLEARANCE_SECONDS
                    )
                    inter.updated_at = now

            elif inter.phase_state == "ped_clearance":
                if inter.clearance_ends_at and now >= inter.clearance_ends_at:
                    if crossing:
                        _set_pedestrian_state(crossing, "DONT_WALK", inter, db, now, events)
                    inter.phase_state = "all_red"
                    inter.phase_started_at = now
                    inter.clearance_ends_at = now + timedelta(
                        seconds=settings.ALL_RED_CLEARANCE_SECONDS
                    )
                    inter.updated_at = now

            elif inter.phase_state == "emergency":
                active_ops = (
                    db.query(models.EmergencyOperation)
                    .filter(
                        models.EmergencyOperation.intersection_id == inter.id,
                        models.EmergencyOperation.status.in_(ENGAGED_OPERATION_STATUSES),
                    )
                    .count()
                )
                if active_ops == 0:
                    _reconcile_intersection_after_op_end(inter, db, now, events)

            else:  # normal
                # Enforce mutual exclusion invariant across conflicting lights
                non_red = [m for m in members if m.current_state != "red"]
                if len(non_red) > 1:
                    keeper = (
                        next((m for m in non_red if m.id == inter.active_light_id), None)
                        or non_red[0]
                    )
                    for m in non_red:
                        if m.id != keeper.id and _are_lights_conflicting(
                            keeper.id, m.id, inter.id, links, db
                        ):
                            _record_signal_change(
                                m, "red", "safety_interlock", db, now, events, intersection=inter
                            )
                    inter.active_light_id = keeper.id
                    non_red = [m for m in members if m.current_state != "red"]

                if not non_red:
                    _restore_normal_cycle(inter, members, db, now, events)
                else:
                    active = (
                        next((m for m in non_red if m.id == inter.active_light_id), None)
                        or non_red[0]
                    )
                    inter.active_light_id = active.id
                    entered = active.state_entered_at or active.updated_at or now
                    elapsed = (now - entered).total_seconds()

                    if active.current_state == "green" and elapsed >= active.current_green_seconds:
                        # If pedestrian priority is eligible at phase end, transition to pedestrian next
                        ped_target = (
                            -crossing.id
                            if _should_trigger_pedestrian_priority(inter, members, crossing, db, now)
                            else None
                        )
                        _start_yellow_clearance(
                            inter,
                            members,
                            target_light_id=ped_target,
                            is_emergency=False,
                            reason="pedestrian_clearance" if ped_target else "normal_cycle",
                            db=db,
                            now=now,
                            events=events,
                        )
                    elif active.current_state == "green" and _should_trigger_pedestrian_priority(
                        inter, members, crossing, db, now
                    ):
                        # Low traffic + waiting pedestrians + vehicle minimum met -> switch early!
                        _start_yellow_clearance(
                            inter,
                            members,
                            target_light_id=-crossing.id,
                            is_emergency=False,
                            reason="pedestrian_clearance",
                            db=db,
                            now=now,
                            events=events,
                        )
                    elif active.current_state == "yellow":
                        inter.phase_state = "yellow_clearance"
                        inter.clearance_ends_at = entered + timedelta(
                            seconds=settings.YELLOW_CLEARANCE_SECONDS
                        )

        db.flush()
        return events


def reconcile_intersections_on_startup(db: Session) -> list[dict[str, Any]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []

        for light in db.query(models.TrafficLight).order_by(models.TrafficLight.id).all():
            _get_or_create_intersection_for_light(light, db)

        open_ops = (
            db.query(models.EmergencyOperation)
            .filter(models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES))
            .all()
        )
        for op in open_ops:
            amb = (
                db.query(models.Ambulance)
                .filter(models.Ambulance.id == op.ambulance_id)
                .first()
            )
            hard_cap = _max_operation_expiry(op)
            expired = False
            if now >= hard_cap:
                expired = True
            elif amb is None or amb.status != "en_route":
                expired = True
            else:
                last_seen = amb.last_seen or now
                stale_for = (now - last_seen).total_seconds()
                if _is_op_entered(op):
                    confirmed = op.last_confirmed_at or last_seen
                    if now >= min(
                        confirmed + timedelta(seconds=settings.EMERGENCY_HOLD_SECONDS),
                        hard_cap,
                    ):
                        expired = True
                elif stale_for > (
                    settings.STALE_AMBULANCE_SECONDS + settings.EMERGENCY_LOST_GRACE_SECONDS
                ):
                    expired = True
                elif op.override_expires_at and now >= op.override_expires_at:
                    expired = True

            if expired:
                previous_status = op.status
                op.status = "expired"
                op.ended_at = now
                op.end_reason = "startup_recovery"
                events.append(
                    {
                        "type": "emergency_operation_expired",
                        "operation_id": op.id,
                        "ambulance_id": op.ambulance_id,
                        "intersection_id": op.intersection_id,
                        "traffic_light_id": op.traffic_light_id,
                        "status": op.status,
                        "previous_status": previous_status,
                        "end_reason": op.end_reason,
                        "ended_at": now.isoformat(),
                        "next_phase": "yellow",
                        "reason": op.end_reason,
                    }
                )

        db.flush()

        for inter in db.query(models.Intersection).all():
            members = _get_intersection_lights(inter, db)
            if not members:
                continue
            links = _get_links_by_light(inter.id, db)

            engaged_ops = (
                db.query(models.EmergencyOperation)
                .filter(
                    models.EmergencyOperation.intersection_id == inter.id,
                    models.EmergencyOperation.status.in_(ENGAGED_OPERATION_STATUSES),
                )
                .order_by(
                    models.EmergencyOperation.priority.desc(),
                    models.EmergencyOperation.started_at.asc(),
                )
                .all()
            )
            if engaged_ops:
                primary = engaged_ops[0]
                target = next(
                    (m for m in members if m.id == primary.traffic_light_id), None
                )
                if target is not None:
                    max_exp = max(
                        (o.override_expires_at for o in engaged_ops if o.override_expires_at),
                        default=primary.override_expires_at,
                    )
                    conflicting_non_red = [
                        m
                        for m in members
                        if m.id != target.id
                        and m.current_state != "red"
                        and _are_lights_conflicting(
                            target.id, m.id, inter.id, links, db
                        )
                    ]
                    if conflicting_non_red and inter.phase_state not in (
                        "yellow_clearance",
                        "all_red",
                    ):
                        _start_yellow_clearance(
                            inter,
                            members,
                            target_light_id=target.id,
                            is_emergency=True,
                            reason="startup_recovery",
                            db=db,
                            now=now,
                            events=events,
                            ambulance_id=primary.ambulance_id,
                            operation_id=primary.id,
                        )
                    elif not conflicting_non_red:
                        inter.is_emergency_mode = True
                        inter.phase_state = "emergency"
                        inter.active_light_id = target.id
                        inter.target_light_id = None
                        inter.clearance_ends_at = None
                        inter.updated_at = now
                        if target.current_state != "green":
                            _record_signal_change(
                                target,
                                "green",
                                "startup_recovery",
                                db,
                                now,
                                events,
                                intersection=inter,
                                ambulance_id=primary.ambulance_id,
                                operation_id=primary.id,
                            )
                        target.controlled_by_ambulance_id = primary.ambulance_id
                        target.current_green_seconds = max(
                            target.current_green_seconds,
                            settings.MAX_EMERGENCY_GREEN_SECONDS,
                        )
                        for m in members:
                            m.is_emergency_override = True
                            m.override_expires_at = max_exp
                    db.flush()
                    continue

            active_ops_count = (
                db.query(models.EmergencyOperation)
                .filter(
                    models.EmergencyOperation.intersection_id == inter.id,
                    models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
                )
                .count()
            )
            if active_ops_count == 0 and (
                inter.is_emergency_mode
                or inter.phase_state in ("pedestrian", "ped_clearance")
                or any(m.is_emergency_override or m.pedestrian_override for m in members)
            ):
                for m in members:
                    if m.current_state != "red":
                        _record_signal_change(
                            m, "red", "startup_recovery", db, now, events, intersection=inter
                        )
                _restore_normal_cycle(inter, members, db, now, events)
            else:
                non_red = [m for m in members if m.current_state != "red"]
                if len(non_red) > 1:
                    keeper = (
                        next((m for m in non_red if m.id == inter.active_light_id), None)
                        or non_red[0]
                    )
                    for m in non_red:
                        if m.id != keeper.id and _are_lights_conflicting(
                            keeper.id, m.id, inter.id, links, db
                        ):
                            _record_signal_change(
                                m, "red", "startup_recovery", db, now, events, intersection=inter
                            )

        db.flush()
        return events


def reset_light_to_default(
    light: models.TrafficLight, db: Session
) -> list[dict[str, Any]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []
        ops = (
            db.query(models.EmergencyOperation)
            .filter(
                models.EmergencyOperation.traffic_light_id == light.id,
                models.EmergencyOperation.status.in_(OPEN_OPERATION_STATUSES),
            )
            .all()
        )
        for op in ops:
            op.status = "cancelled"
            op.ended_at = now
            op.end_reason = "manual_reset"

        inter, _ = _get_or_create_intersection_for_light(light, db)
        _reconcile_intersection_after_op_end(inter, db, now, events)
        db.flush()
        return events


def adjust_timing_for_congestion(
    light: models.TrafficLight, db: Session
) -> dict[str, Any]:
    with _traffic_lock:
        now = models.utcnow()
        # Congestion-based retiming must never mutate an emergency-controlled signal.
        if light.is_emergency_override or light.controlled_by_ambulance_id is not None:
            return {
                "mode": "emergency",
                "green_seconds": light.current_green_seconds,
                "state": light.current_state,
                "skipped": True,
                "reason": "emergency_control_active",
            }
        _adjust_single_light_normal_timing(light)
        light.updated_at = now

        db.flush()
        return {
            "mode": "normal",
            "green_seconds": light.current_green_seconds,
            "state": light.current_state,
        }


def update_road_congestion(
    road_id: int,
    congestion_level: Optional[str],
    db: Session,
    vehicle_count: Optional[int] = None,
    density: Optional[float] = None,
    average_speed_kmh: Optional[float] = None,
    is_standstill: Optional[bool] = None,
    confidence: Optional[float] = None,
    camera_id: Optional[str] = None,
    observed_at: Optional[datetime] = None,
) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    with _traffic_lock:
        now = models.utcnow()
        obs_time = observed_at or now
        events: list[dict[str, Any]] = []
        road = db.query(models.Road).filter(models.Road.id == road_id).first()
        if not road:
            return None, events

        # Reject stale traffic observations
        if road.last_observation_at and obs_time < road.last_observation_at:
            return (
                {
                    "road_id": road.id,
                    "intersection_id": road.intersection_id,
                    "congestion_level": road.congestion_level,
                    "color": congestion_color(road.congestion_level),
                    "vehicle_count": road.vehicle_count,
                    "is_standstill": road.is_standstill,
                    "stale_ignored": True,
                },
                events,
            )

        resolved_level, standstill_flag = classify_congestion(
            explicit_level=congestion_level,
            vehicle_count=vehicle_count,
            average_speed_kmh=average_speed_kmh,
            is_standstill=is_standstill,
        )

        road.congestion_level = resolved_level
        road.is_standstill = standstill_flag
        if vehicle_count is not None:
            road.vehicle_count = vehicle_count
        if density is not None:
            road.traffic_density = density
        if average_speed_kmh is not None:
            road.average_speed_kmh = average_speed_kmh
        road.last_observation_at = obs_time
        road.updated_at = now

        db.add(
            models.TrafficObservation(
                road_id=road.id,
                intersection_id=road.intersection_id,
                traffic_light_id=road.traffic_light_id,
                camera_id=camera_id,
                vehicle_count=vehicle_count,
                density=density,
                average_speed_kmh=average_speed_kmh,
                is_standstill=standstill_flag,
                congestion_level=resolved_level,
                confidence=confidence,
                observed_at=obs_time,
                created_at=now,
            )
        )

        if road.traffic_light_id:
            light = (
                db.query(models.TrafficLight)
                .filter(models.TrafficLight.id == road.traffic_light_id)
                .first()
            )
            if light:
                light.congestion_level = resolved_level
                adjust_timing_for_congestion(light, db)

        color = congestion_color(resolved_level)
        events.append(
            {
                "type": "road_congestion_updated",
                "road_id": road.id,
                "intersection_id": road.intersection_id,
                "traffic_light_id": road.traffic_light_id,
                "name": road.name,
                "congestion_level": road.congestion_level,
                "color": color,
                "vehicle_count": road.vehicle_count,
                "traffic_density": road.traffic_density,
                "average_speed_kmh": road.average_speed_kmh,
                "is_standstill": road.is_standstill,
                "is_stale": False,
                "last_observation_at": obs_time.isoformat(),
                "updated_at": now.isoformat(),
            }
        )
        db.flush()
        return (
            {
                "road_id": road.id,
                "intersection_id": road.intersection_id,
                "congestion_level": road.congestion_level,
                "color": color,
                "vehicle_count": road.vehicle_count,
                "is_standstill": road.is_standstill,
            },
            events,
        )


def simulate_ambulance_movement(db: Session) -> list[dict[str, Any]]:
    with _traffic_lock:
        now = models.utcnow()
        events: list[dict[str, Any]] = []
        ambs = (
            db.query(models.Ambulance)
            .filter(
                models.Ambulance.is_simulated == True,  # noqa: E712
                models.Ambulance.status == "en_route",
            )
            .all()
        )
        for amb in ambs:
            step = 0.0005
            amb.latitude = max(-89.9, min(89.9, amb.latitude + random.uniform(-step, step)))
            amb.longitude = max(-179.9, min(179.9, amb.longitude + random.uniform(-step, step)))
            amb.speed_kmh = round(random.uniform(30, 80), 1)
            amb.heading = round(random.uniform(0, 360), 1)
            amb.last_seen = now

            action, move_events = on_ambulance_moved(amb, db)
            events.extend(move_events)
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
                        "is_simulated": True,
                    },
                    "traffic_action": action,
                }
            )
        db.flush()
        return events
