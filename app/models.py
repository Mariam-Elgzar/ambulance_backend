from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import relationship

from .database import Base


def utcnow() -> datetime:
    """Return timezone-naive UTC datetime without Python 3.12 deprecation warnings."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ============================================================
# Users
# ============================================================
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="user", nullable=False)  # "user" or "admin"
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    events = relationship("AmbulanceEvent", back_populates="reported_by")


# ============================================================
# Traffic Lights
# ============================================================
class TrafficLight(Base):
    __tablename__ = "traffic_lights"

    id = Column(Integer, primary_key=True, index=True)
    osm_node_id = Column(String, unique=True, index=True, nullable=True)
    name = Column(String, nullable=False, unique=True)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    approach_heading = Column(Float, nullable=True)  # 0-360 expected vehicle approach bearing
    direction_label = Column(String, nullable=True)  # e.g. "NB", "EB", "SB", "WB"
    current_state = Column(String, default="red", nullable=False)  # red / yellow / green
    default_green_seconds = Column(Integer, default=60, nullable=False)
    current_green_seconds = Column(Integer, default=60, nullable=False)
    is_emergency_override = Column(Boolean, default=False, nullable=False, index=True)
    pedestrian_override = Column(Boolean, default=False, nullable=False)
    congestion_level = Column(String, default="low", nullable=False)  # low / medium / high / standstill / unknown
    controlled_by_ambulance_id = Column(
        Integer,
        ForeignKey(
            "ambulances.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_traffic_light_controlled_by_amb",
        ),
        nullable=True,
    )
    override_expires_at = Column(DateTime, nullable=True)
    state_entered_at = Column(DateTime, default=utcnow, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    intersection_links = relationship("IntersectionLight", back_populates="traffic_light")


# ============================================================
# Intersections & Explicit Movement / Conflict Model
# ============================================================
class Intersection(Base):
    __tablename__ = "intersections"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    active_light_id = Column(
        Integer,
        ForeignKey(
            "traffic_lights.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_intersection_active_light",
        ),
        nullable=True,
    )
    # normal | yellow_clearance | all_red | emergency | pedestrian | ped_clearance
    phase_state = Column(String, default="normal", nullable=False)
    target_light_id = Column(Integer, nullable=True)
    phase_started_at = Column(DateTime, default=utcnow, nullable=True)
    clearance_ends_at = Column(DateTime, nullable=True)
    is_emergency_mode = Column(Boolean, default=False, nullable=False, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    lights = relationship(
        "IntersectionLight",
        back_populates="intersection",
        cascade="all, delete-orphan",
        order_by="IntersectionLight.phase_order",
    )


class IntersectionLight(Base):
    __tablename__ = "intersection_lights"

    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="CASCADE"), primary_key=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="CASCADE"), primary_key=True
    )
    phase_order = Column(Integer, default=0, nullable=False)
    phase_group = Column(Integer, default=0, nullable=False)  # lights in same group can run together if non-conflicting
    direction_label = Column(String, nullable=True)

    intersection = relationship("Intersection", back_populates="lights")
    traffic_light = relationship("TrafficLight", back_populates="intersection_links")

    __table_args__ = (
        # A traffic light may belong to exactly one intersection (single source of control).
        UniqueConstraint("traffic_light_id", name="uq_intersection_light_single_owner"),
    )


class SignalConflict(Base):
    """Explicit conflict matrix between two traffic lights within an intersection."""
    __tablename__ = "signal_conflicts"

    id = Column(Integer, primary_key=True, index=True)
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    light_a_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="CASCADE"), nullable=False
    )
    light_b_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="CASCADE"), nullable=False
    )
    is_conflicting = Column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint("intersection_id", "light_a_id", "light_b_id", name="uq_signal_conflict_pair"),
    )


# ============================================================
# Roads & Traffic Observations
# ============================================================
class Road(Base):
    __tablename__ = "roads"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    direction_label = Column(String, nullable=True)
    start_latitude = Column(Float, nullable=True)
    start_longitude = Column(Float, nullable=True)
    end_latitude = Column(Float, nullable=True)
    end_longitude = Column(Float, nullable=True)
    waypoints_json = Column(Text, nullable=True)
    congestion_level = Column(String, default="low", nullable=False)  # low | medium | high | standstill | unknown
    vehicle_count = Column(Integer, nullable=True)
    traffic_density = Column(Float, nullable=True)
    average_speed_kmh = Column(Float, nullable=True)
    is_standstill = Column(Boolean, default=False, nullable=False)
    last_observation_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class TrafficObservation(Base):
    __tablename__ = "traffic_observations"

    id = Column(Integer, primary_key=True, index=True)
    road_id = Column(
        Integer, ForeignKey("roads.id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True
    )
    camera_id = Column(String, nullable=True)
    vehicle_count = Column(Integer, nullable=True)
    density = Column(Float, nullable=True)
    average_speed_kmh = Column(Float, nullable=True)
    is_standstill = Column(Boolean, default=False, nullable=False)
    congestion_level = Column(String, nullable=False)
    confidence = Column(Float, nullable=True)
    observed_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


# ============================================================
# Pedestrian Crossings & Observations
# ============================================================
class PedestrianCrossing(Base):
    __tablename__ = "pedestrian_crossings"

    id = Column(Integer, primary_key=True, index=True)
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True
    )
    name = Column(String, nullable=False)
    pedestrian_state = Column(String, default="DONT_WALK", nullable=False)  # DONT_WALK | WALK | CLEARANCE
    pedestrian_phase_seconds = Column(Integer, default=40, nullable=False)
    cooldown_seconds = Column(Integer, default=45, nullable=False)
    pedestrians_present = Column(Boolean, default=False, nullable=False)
    waiting_count = Column(Integer, nullable=True)
    crossing_occupied = Column(Boolean, nullable=True)
    last_pedestrian_phase_at = Column(DateTime, nullable=True)
    phase_started_at = Column(DateTime, nullable=True)
    phase_ends_at = Column(DateTime, nullable=True)
    last_observation_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class PedestrianObservation(Base):
    __tablename__ = "pedestrian_observations"

    id = Column(Integer, primary_key=True, index=True)
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    crossing_id = Column(
        Integer, ForeignKey("pedestrian_crossings.id", ondelete="SET NULL"), nullable=True
    )
    camera_id = Column(String, nullable=True)
    pedestrians_present = Column(Boolean, nullable=False)
    waiting_count = Column(Integer, nullable=True)
    crossing_occupied = Column(Boolean, nullable=True)
    confidence = Column(Float, nullable=True)
    observed_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


# ============================================================
# Cameras Registry
# ============================================================
class Camera(Base):
    __tablename__ = "cameras"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=False)
    location_name = Column(String, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    road_id = Column(Integer, ForeignKey("roads.id", ondelete="SET NULL"), nullable=True)
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True
    )
    approach_heading = Column(Float, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    assignment_version = Column(Integer, default=1, nullable=False)
    assigned_at = Column(DateTime, default=utcnow, nullable=True)
    last_detection_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


class CameraAssignmentHistory(Base):
    """Audit trail of single-camera (CAM-001) monitoring assignments."""
    __tablename__ = "camera_assignment_history"

    id = Column(Integer, primary_key=True, index=True)
    camera_id = Column(
        String, ForeignKey("cameras.camera_id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assignment_version = Column(Integer, nullable=False, default=1)
    assigned_by_user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    assigned_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    unassigned_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False, index=True)
    notes = Column(String, nullable=True)


class MonitoringSession(Base):
    """Tracks a single live stream or pre-recorded video processing session for CAM-001."""
    __tablename__ = "monitoring_sessions"

    id = Column(Integer, primary_key=True, index=True)
    session_uid = Column(String, unique=True, index=True, nullable=False)
    camera_id = Column(
        String, ForeignKey("cameras.camera_id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_type = Column(String, default="live", nullable=False, index=True)  # live | prerecorded
    source_name = Column(String, nullable=True)
    status = Column(String, default="active", nullable=False, index=True)  # active | completed | interrupted
    frame_count = Column(Integer, default=0, nullable=False)
    started_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    ended_at = Column(DateTime, nullable=True)
    last_activity_at = Column(DateTime, default=utcnow, nullable=False)


class SessionTrackedObject(Base):
    """Exact-once tracked object registry per session to prevent repeated-frame inflation."""
    __tablename__ = "session_tracked_objects"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        Integer, ForeignKey("monitoring_sessions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    object_class = Column(String, nullable=False)  # persons | cars | motorcycles | buses | trucks | ambulances
    track_id = Column(String, nullable=False)
    first_seen_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("session_id", "object_class", "track_id", name="uq_session_class_track"),
    )


class TrafficStatisticsEvent(Base):
    """Persistent, deduplicated AI traffic class count observations per camera/signal/session."""
    __tablename__ = "traffic_statistics_events"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        Integer, ForeignKey("monitoring_sessions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    camera_id = Column(String, nullable=False, index=True)
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assignment_id = Column(
        Integer, ForeignKey("camera_assignment_history.id", ondelete="SET NULL"), nullable=True, index=True
    )
    assignment_version = Column(Integer, nullable=False, default=1)
    event_id = Column(String, nullable=True)
    source = Column(String, default="ai", nullable=False, index=True)  # ai | simulated
    source_type = Column(String, default="live", nullable=True)  # live | prerecorded
    is_simulated = Column(Boolean, default=False, nullable=False, index=True)
    counting_mode = Column(String, default="frame_detection", nullable=False)  # frame_detection | line_crossing | track_id
    event_timestamp = Column(DateTime, nullable=False, index=True)
    received_at = Column(DateTime, default=utcnow, nullable=False)

    persons_count = Column(Integer, nullable=True)
    cars_count = Column(Integer, nullable=True)
    motorcycles_count = Column(Integer, nullable=True)
    buses_count = Column(Integer, nullable=True)
    trucks_count = Column(Integer, nullable=True)
    ambulances_count = Column(Integer, nullable=True)
    tracking_ids_json = Column(Text, nullable=True)

    __table_args__ = (
        Index("ix_traffic_stats_light_ts", "traffic_light_id", "event_timestamp"),
        Index("ix_traffic_stats_inter_ts", "intersection_id", "event_timestamp"),
        Index("ix_traffic_stats_session_ts", "session_id", "event_timestamp"),
        Index(
            "ux_traffic_stats_cam_event",
            "camera_id",
            "event_id",
            unique=True,
            sqlite_where=text("event_id IS NOT NULL"),
            postgresql_where=text("event_id IS NOT NULL"),
        ),
    )


# ============================================================
# Ambulances (speed_kmh and heading are nullable -> never fake 0.0!)
# ============================================================
class Ambulance(Base):
    __tablename__ = "ambulances"

    id = Column(Integer, primary_key=True, index=True)
    tracker_id = Column(String, unique=True, index=True, nullable=True)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    status = Column(String, default="available", nullable=False, index=True)  # available / en_route / on_scene
    priority = Column(Integer, default=1, nullable=False)
    speed_kmh = Column(Float, nullable=True, default=None)
    heading = Column(Float, nullable=True, default=None)
    road_id = Column(Integer, ForeignKey("roads.id", ondelete="SET NULL"), nullable=True)
    is_simulated = Column(Boolean, default=False, nullable=False)
    route_waypoints_json = Column(Text, nullable=True)
    last_seen = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False, index=True)
    last_detected_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)


# ============================================================
# Ambulance Detection Events
# ============================================================
class AmbulanceEvent(Base):
    __tablename__ = "ambulance_events"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=utcnow, nullable=False, index=True)
    detected_at = Column(DateTime, nullable=True)
    ambulance_id = Column(
        Integer, ForeignKey("ambulances.id", ondelete="SET NULL"), nullable=True, index=True
    )
    tracker_id = Column(String, nullable=True, index=True)
    camera_id = Column(String, nullable=True)
    camera_location = Column(String, nullable=True)
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True
    )
    location_name = Column(String, nullable=True, index=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    image_path = Column(String, nullable=True)
    confidence = Column(Float, nullable=True)
    data_quality = Column(Text, nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    reported_by = relationship("User", back_populates="events")


# ============================================================
# Emergency Operations & Ambulance Passage Statistics
# ============================================================
class EmergencyOperation(Base):
    __tablename__ = "emergency_operations"

    id = Column(Integer, primary_key=True, index=True)
    ambulance_id = Column(
        Integer, ForeignKey("ambulances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # pending | queued | clearing | active | entered_intersection | completed | expired | cancelled
    status = Column(String, default="queued", nullable=False, index=True)
    priority = Column(Integer, default=1, nullable=False)
    started_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    activated_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    override_expires_at = Column(DateTime, nullable=True)
    last_confirmed_at = Column(DateTime, default=utcnow, nullable=False)
    end_reason = Column(String, nullable=True)
    previous_signal_state = Column(String, nullable=True)

    # Confirmed lifecycle timestamps / telemetry used for exact passage detection.
    entered_intersection_at = Column(DateTime, nullable=True)
    passed_at = Column(DateTime, nullable=True)
    min_distance_meters = Column(Float, nullable=True)
    last_distance_meters = Column(Float, nullable=True)

    __table_args__ = (
        Index("ix_emergency_ops_intersection_status", "intersection_id", "status"),
        # At most one open operation per ambulance/intersection/light (race-condition guard).
        Index(
            "ux_emergency_ops_open",
            "ambulance_id",
            "intersection_id",
            "traffic_light_id",
            unique=True,
            sqlite_where=text(
                "status IN ('pending', 'queued', 'clearing', 'active', 'entered_intersection')"
            ),
            postgresql_where=text(
                "status IN ('pending', 'queued', 'clearing', 'active', 'entered_intersection')"
            ),
        ),
    )


class AmbulancePassage(Base):
    """Exact-once count of successful ambulance passages per traffic light & intersection."""
    __tablename__ = "ambulance_passages"

    id = Column(Integer, primary_key=True, index=True)
    ambulance_id = Column(
        Integer, ForeignKey("ambulances.id", ondelete="CASCADE"), nullable=False, index=True
    )
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    operation_id = Column(
        Integer, ForeignKey("emergency_operations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    passed_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    passage_method = Column(String, default="geofence_exit", nullable=False)
    passage_direction = Column(String, nullable=True)
    previous_signal_state = Column(String, nullable=True)
    emergency_started_at = Column(DateTime, nullable=True)
    emergency_ended_at = Column(DateTime, nullable=True)
    confirmed = Column(Boolean, default=True, nullable=False)

    __table_args__ = (
        UniqueConstraint("operation_id", "traffic_light_id", name="uq_passage_operation_light"),
    )


# ============================================================
# Traffic Signal Audit Logs
# ============================================================
class TrafficSignalLog(Base):
    __tablename__ = "traffic_signal_logs"

    id = Column(Integer, primary_key=True, index=True)
    traffic_light_id = Column(
        Integer, ForeignKey("traffic_lights.id", ondelete="CASCADE"), nullable=False, index=True
    )
    intersection_id = Column(
        Integer, ForeignKey("intersections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    ambulance_id = Column(
        Integer, ForeignKey("ambulances.id", ondelete="SET NULL"), nullable=True
    )
    operation_id = Column(
        Integer, ForeignKey("emergency_operations.id", ondelete="SET NULL"), nullable=True
    )
    previous_state = Column(String, nullable=False)
    new_state = Column(String, nullable=False)
    reason = Column(String, nullable=False)
    changed_at = Column(DateTime, default=utcnow, nullable=False, index=True)


# ============================================================
# System & AI Health Logs
# ============================================================
class SystemLog(Base):
    __tablename__ = "system_logs"

    id = Column(Integer, primary_key=True, index=True)
    level = Column(String, default="INFO", nullable=False, index=True)
    category = Column(String, nullable=False, index=True)
    message = Column(String, nullable=False)
    details = Column(Text, nullable=True)
    notified_admin = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
