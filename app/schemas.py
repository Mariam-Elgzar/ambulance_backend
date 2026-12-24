import math
from datetime import datetime, timezone
from typing import Dict, List, Optional
from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, field_validator


def _normalize_utc_naive(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _validate_finite(v: Optional[float], name: str) -> Optional[float]:
    if v is not None and not math.isfinite(v):
        raise ValueError(f"{name} must be a finite number")
    return v


# ============================================================
# User & Auth Schemas
# ============================================================
class UserCreate(BaseModel):
    full_name: str = Field(..., min_length=3, max_length=50)
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=64)

    @field_validator("full_name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        stripped = v.strip()
        if len(stripped) < 3:
            raise ValueError("full_name must contain at least 3 non-space characters")
        return stripped

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v.encode("utf-8")) > 72:
            raise ValueError("password must not exceed 72 bytes")
        if not (any(c.isalpha() for c in v) and any(c.isdigit() for c in v)):
            raise ValueError("password must contain both letters and numbers")
        return v


class UserLogin(BaseModel):
    email: EmailStr
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    email: EmailStr
    role: str
    is_active: bool = True
    created_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    refresh_token: Optional[str] = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str


# ============================================================
# Manual Event Schemas
# ============================================================
class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: datetime
    detected_at: Optional[datetime] = None
    ambulance_id: Optional[int] = None
    tracker_id: Optional[str] = None
    camera_id: Optional[str] = None
    camera_location: Optional[str] = None
    traffic_light_id: Optional[int] = None
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    image_path: Optional[str] = None
    confidence: Optional[float] = None


# ============================================================
# AI Integration Schemas
# ============================================================
class TelemetryQualityOut(BaseModel):
    has_speed: bool = False
    has_heading: bool = False
    has_camera_id: bool = False
    has_location_name: bool = False
    encoding_warning: Optional[str] = None
    is_stale: bool = False


class AIEventIn(BaseModel):
    tracker_id: Optional[str] = Field(
        None,
        max_length=64,
        validation_alias=AliasChoices("tracker_id", "plate_number"),
    )
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    confidence: float = Field(..., ge=0.0, le=1.0)
    speed_kmh: Optional[float] = Field(None, ge=0.0, le=300.0)
    heading: Optional[float] = Field(None, ge=0.0, le=360.0)
    priority: int = Field(default=1, ge=1, le=5)
    camera_id: Optional[str] = Field(None, max_length=64)
    location_name: Optional[str] = Field(None, max_length=120)
    is_simulated: bool = False
    route_waypoints: Optional[List[List[float]]] = None
    timestamp: Optional[datetime] = None

    @field_validator("tracker_id")
    @classmethod
    def clean_tracker(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().upper()
        return cleaned if cleaned else None

    @field_validator("camera_id", "location_name")
    @classmethod
    def clean_optional_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        stripped = v.strip()
        return stripped if stripped else None

    @field_validator("latitude", "longitude", "confidence", "speed_kmh", "heading")
    @classmethod
    def check_finite(cls, v: Optional[float], info) -> Optional[float]:
        return _validate_finite(v, info.field_name)

    @field_validator("timestamp")
    @classmethod
    def normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc_naive(v)


class TrafficActionOut(BaseModel):
    opened_light: Optional[str] = None
    opened_light_id: Optional[int] = None
    intersection_id: Optional[int] = None
    closed_lights: List[str] = Field(default_factory=list)
    closed_light_ids: List[int] = Field(default_factory=list)
    green_seconds: Optional[int] = None
    distance_meters: Optional[int] = None
    mode: Optional[str] = None
    operation_id: Optional[int] = None
    operation_status: Optional[str] = None


class AIEventOut(BaseModel):
    status: str = "success"  # success | ignored | stale_ignored
    event_id: Optional[int] = None
    ambulance_id: Optional[int] = None
    deduplicated: bool = False
    image_path: Optional[str] = None
    telemetry_quality: Optional[TelemetryQualityOut] = None
    traffic_action: Optional[TrafficActionOut] = None
    message: Optional[str] = None


class AILocationIn(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    speed_kmh: Optional[float] = Field(None, ge=0.0, le=300.0)
    heading: Optional[float] = Field(None, ge=0.0, le=360.0)
    priority: Optional[int] = Field(None, ge=1, le=5)
    camera_id: Optional[str] = Field(None, max_length=64)
    is_simulated: Optional[bool] = None
    route_waypoints: Optional[List[List[float]]] = None
    timestamp: Optional[datetime] = None

    @field_validator("latitude", "longitude", "speed_kmh", "heading")
    @classmethod
    def check_finite(cls, v: Optional[float], info) -> Optional[float]:
        return _validate_finite(v, info.field_name)

    @field_validator("timestamp")
    @classmethod
    def normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc_naive(v)


class AILocationOut(BaseModel):
    status: str
    ambulance_id: int
    updated: bool
    nearest_light: Optional[str] = None
    nearest_light_id: Optional[int] = None
    light_state: Optional[str] = None
    telemetry_quality: Optional[TelemetryQualityOut] = None
    traffic_action: Optional[TrafficActionOut] = None
    message: Optional[str] = None


class AICongestionIn(BaseModel):
    congestion_level: Optional[str] = Field(
        None, pattern="^(low|medium|high|standstill)$"
    )
    vehicle_count: Optional[int] = Field(None, ge=0, le=10000)
    density: Optional[float] = Field(None, ge=0.0)
    average_speed_kmh: Optional[float] = Field(None, ge=0.0, le=200.0)
    is_standstill: Optional[bool] = None
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    camera_id: Optional[str] = Field(None, max_length=64)
    source: Optional[str] = Field(None, max_length=64)
    timestamp: Optional[datetime] = None

    @field_validator("timestamp")
    @classmethod
    def normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc_naive(v)


class AICongestionOut(BaseModel):
    status: str
    road_id: int
    intersection_id: Optional[int] = None
    congestion_level: str
    color: str
    vehicle_count: Optional[int] = None
    is_standstill: bool = False


class AIPedestrianIn(BaseModel):
    intersection_id: Optional[int] = None
    crossing_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    pedestrians_present: bool
    waiting_count: Optional[int] = Field(None, ge=0, le=500)
    crossing_occupied: Optional[bool] = None
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)
    camera_id: Optional[str] = Field(None, max_length=64)
    is_simulated: Optional[bool] = None
    route_waypoints: Optional[List[List[float]]] = None
    timestamp: Optional[datetime] = None

    @field_validator("timestamp")
    @classmethod
    def normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc_naive(v)


class AIPedestrianOut(BaseModel):
    status: str
    intersection_id: int
    crossing_id: int
    pedestrian_state: str
    pedestrian_phase_seconds: int
    activated_priority: bool = False
    message: Optional[str] = None


# ============================================================
# Cameras & Intersections Config Schemas
# ============================================================
class CameraIn(BaseModel):
    camera_id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    location_name: Optional[str] = Field(None, max_length=120)
    latitude: Optional[float] = Field(None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(None, ge=-180.0, le=180.0)
    road_id: Optional[int] = None
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    approach_heading: Optional[float] = Field(None, ge=0.0, le=360.0)


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    camera_id: str
    name: str
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    road_id: Optional[int] = None
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    approach_heading: Optional[float] = None
    is_active: bool
    last_seen_at: Optional[datetime] = None


# ============================================================
# Live Map, Pedestrian, Passage & Operations Schemas
# ============================================================
class AmbulanceStatusUpdate(BaseModel):
    status: str = Field(..., pattern="^(available|en_route|on_scene)$")


class MapLightOut(BaseModel):
    id: int
    osm_node_id: Optional[str] = None
    name: str
    lat: float
    lng: float
    approach_heading: Optional[float] = None
    direction_label: Optional[str] = None
    intersection_id: Optional[int] = None
    phase_group: int = 0
    state: str
    green_seconds: int
    phase_started_at: Optional[datetime] = None
    phase_ends_at: Optional[datetime] = None
    remaining_seconds: Optional[int] = None
    next_state: Optional[str] = None
    next_phase_duration_seconds: Optional[int] = None
    control_mode: str = "normal"  # normal | pedestrian | emergency
    phase_mode_label: str = "Normal Cycle"
    congestion: str
    is_emergency: bool
    is_pedestrian_priority: bool = False
    controlled_by_ambulance_id: Optional[int] = None
    override_expires_at: Optional[datetime] = None
    passage_count: int = 0
    recent_passages: List["AmbulancePassageOut"] = Field(default_factory=list)
    updated_at: datetime


class MapRoadOut(BaseModel):
    id: int
    name: str
    traffic_light_id: Optional[int] = None
    intersection_id: Optional[int] = None
    direction_label: Optional[str] = None
    start_lat: Optional[float] = None
    start_lng: Optional[float] = None
    end_lat: Optional[float] = None
    end_lng: Optional[float] = None
    waypoints: Optional[List[List[float]]] = None
    congestion: str
    color: str
    vehicle_count: Optional[int] = None
    traffic_density: Optional[float] = None
    average_speed_kmh: Optional[float] = None
    is_standstill: bool = False
    is_stale: bool = False
    last_observation_at: Optional[datetime] = None
    updated_at: datetime


class MapAmbulanceOut(BaseModel):
    id: int
    tracker_id: Optional[str] = None
    label: str
    lat: float
    lng: float
    status: str
    priority: int
    speed_kmh: Optional[float] = None
    heading: Optional[float] = None
    road_id: Optional[int] = None
    is_simulated: bool
    is_stale: bool = False
    last_seen: datetime
    last_detected_at: Optional[datetime] = None
    active_operation_id: Optional[int] = None
    route_waypoints: Optional[List[List[float]]] = None
    upcoming_intersections: List[str] = Field(default_factory=list)


class PedestrianCrossingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    intersection_id: int
    traffic_light_id: Optional[int] = None
    name: str
    pedestrian_state: str
    pedestrian_phase_seconds: int
    pedestrians_present: bool
    waiting_count: Optional[int] = None
    crossing_occupied: Optional[bool] = None
    phase_started_at: Optional[datetime] = None
    phase_ends_at: Optional[datetime] = None
    last_pedestrian_phase_at: Optional[datetime] = None
    last_observation_at: Optional[datetime] = None


class MapIntersectionOut(BaseModel):
    id: int
    name: str
    lat: Optional[float] = None
    lng: Optional[float] = None
    active_light_id: Optional[int] = None
    target_light_id: Optional[int] = None
    phase_state: str
    is_emergency_mode: bool
    clearance_ends_at: Optional[datetime] = None
    light_ids: List[int] = Field(default_factory=list)
    passage_count: int = 0
    pedestrian_state: Optional[str] = None


class EmergencyOperationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ambulance_id: int
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    status: str
    priority: int
    started_at: datetime
    activated_at: Optional[datetime] = None
    entered_intersection_at: Optional[datetime] = None
    passed_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    override_expires_at: Optional[datetime] = None
    last_confirmed_at: datetime
    min_distance_meters: Optional[float] = None
    last_distance_meters: Optional[float] = None
    end_reason: Optional[str] = None


class SignalLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    traffic_light_id: int
    intersection_id: Optional[int] = None
    ambulance_id: Optional[int] = None
    operation_id: Optional[int] = None
    previous_state: str
    new_state: str
    reason: str
    changed_at: datetime


class AmbulancePassageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ambulance_id: int
    traffic_light_id: int
    intersection_id: Optional[int] = None
    operation_id: Optional[int] = None
    passed_at: datetime
    passage_method: str
    passage_direction: Optional[str] = None
    previous_signal_state: Optional[str] = None
    emergency_started_at: Optional[datetime] = None
    emergency_ended_at: Optional[datetime] = None
    confirmed: bool = True


class LightPassageSummaryOut(BaseModel):
    traffic_light_id: int
    light_name: str
    intersection_id: Optional[int] = None
    passage_count: int


class PassageStatsOut(BaseModel):
    total_passages: int
    by_light: Dict[int, int] = Field(default_factory=dict)
    by_light_details: List[LightPassageSummaryOut] = Field(default_factory=list)
    by_intersection: Dict[int, int] = Field(default_factory=dict)
    by_ambulance: Dict[int, int] = Field(default_factory=dict)
    recent_passages: List[AmbulancePassageOut] = Field(default_factory=list)


class OverpassSyncIn(BaseModel):
    south: float = Field(..., ge=-90.0, le=90.0)
    west: float = Field(..., ge=-180.0, le=180.0)
    north: float = Field(..., ge=-90.0, le=90.0)
    east: float = Field(..., ge=-180.0, le=180.0)


class OverpassSyncOut(BaseModel):
    status: str = "success"
    added_count: int
    existing_count: int
    total_in_bounds: int
    source: str = "overpass"


class AIConnectionStatusOut(BaseModel):
    status: str
    last_seen_at: Optional[datetime] = None
    last_heartbeat_at: Optional[datetime] = None
    last_detection_at: Optional[datetime] = None
    seconds_since_last_seen: Optional[float] = None


class TrafficClassCountsIn(BaseModel):
    persons: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("persons", "person", "people")
    )
    cars: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("cars", "car")
    )
    motorcycles: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("motorcycles", "motorcycle", "motorbike")
    )
    buses: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("buses", "bus")
    )
    trucks: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("trucks", "truck")
    )
    ambulances: Optional[int] = Field(
        None, ge=0, le=100000, validation_alias=AliasChoices("ambulances", "ambulance")
    )


class TrafficDetectionItemIn(BaseModel):
    object_class: str = Field(
        ...,
        min_length=1,
        max_length=32,
        validation_alias=AliasChoices("class", "object_class", "label", "class_name", "name"),
    )
    track_id: Optional[str] = Field(None, max_length=64)
    confidence: Optional[float] = Field(None, ge=0.0, le=1.0)

    @field_validator("track_id", mode="before")
    @classmethod
    def coerce_track_id(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        s = str(v).strip()
        return s or None


class MonitoringSessionStartIn(BaseModel):
    camera_id: str = Field(default="CAM-001", min_length=1, max_length=64)
    source_type: str = Field(default="live", pattern="^(live|prerecorded)$")
    source_name: Optional[str] = Field(None, max_length=255)
    traffic_light_id: Optional[int] = Field(None, ge=1)
    force_new: bool = False

    @field_validator("camera_id")
    @classmethod
    def clean_cam(cls, v: str) -> str:
        return v.strip().upper()


class MonitoringSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    session_uid: str
    camera_id: str
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    source_type: str
    source_name: Optional[str] = None
    status: str
    frame_count: int = 0
    started_at: datetime
    ended_at: Optional[datetime] = None
    last_activity_at: datetime


class AITrafficStatsIn(BaseModel):
    camera_id: str = Field(default="CAM-001", min_length=1, max_length=64)
    session_id: Optional[int | str] = None
    intersection_id: Optional[int | str] = None
    signal_id: Optional[int | str] = Field(
        None, validation_alias=AliasChoices("signal_id", "traffic_light_id")
    )
    assignment_version: Optional[int] = Field(None, ge=1)
    timestamp: Optional[datetime] = None
    source: str = Field(default="ai", pattern="^(ai|simulated)$")
    source_type: Optional[str] = Field(None, pattern="^(live|prerecorded)$")
    event_id: Optional[str] = Field(None, max_length=128)
    counting_mode: str = Field(
        default="frame_detection",
        pattern="^(frame_detection|line_crossing|track_id)$",
    )
    counts: Optional[TrafficClassCountsIn] = None
    detections: Optional[List[TrafficDetectionItemIn]] = None

    @field_validator("camera_id")
    @classmethod
    def clean_camera_id(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not cleaned:
            raise ValueError("camera_id cannot be empty")
        return cleaned

    @field_validator("source", mode="before")
    @classmethod
    def normalize_source(cls, v: object) -> str:
        if v is None:
            return "ai"
        s = str(v).strip().lower()
        if s in ("simulated", "sim", "simulator"):
            return "simulated"
        if s in ("ai", "yolo", "camera", "live", "model", "webcam", "rtsp"):
            return "ai"
        return s

    @field_validator("timestamp")
    @classmethod
    def normalize_ts(cls, v: Optional[datetime]) -> Optional[datetime]:
        return _normalize_utc_naive(v)


class TrafficClassCountsOut(BaseModel):
    persons: Optional[int] = None
    cars: Optional[int] = None
    motorcycles: Optional[int] = None
    buses: Optional[int] = None
    trucks: Optional[int] = None
    ambulances: Optional[int] = None


class AITrafficStatsOut(BaseModel):
    status: str = "success"  # success | deduplicated | stale_ignored | stale_assignment_ignored
    stat_event_id: Optional[int] = None
    session_id: Optional[str] = None
    deduplicated: bool = False
    camera_id: str
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    assignment_version: Optional[int] = None
    source: str = "ai"
    source_type: str = "live"
    counting_mode: str = "frame_detection"
    counts: TrafficClassCountsOut
    message: Optional[str] = None


class CameraAssignmentIn(BaseModel):
    intersection_id: int = Field(..., ge=1)
    traffic_light_id: int = Field(..., ge=1)
    notes: Optional[str] = Field(None, max_length=255)


class CameraAssignmentOut(BaseModel):
    camera_id: str
    camera_name: str
    intersection_id: Optional[int] = None
    intersection_name: Optional[str] = None
    traffic_light_id: Optional[int] = None
    signal_name: Optional[str] = None
    assignment_version: int = 1
    assigned_at: Optional[datetime] = None
    last_detection_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    ai_status: Optional[str] = None


class TrafficStatRecentEventOut(BaseModel):
    id: int
    session_id: Optional[int] = None
    camera_id: str
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    source: str
    source_type: Optional[str] = None
    is_simulated: bool
    counting_mode: str
    event_timestamp: datetime
    persons: Optional[int] = None
    cars: Optional[int] = None
    motorcycles: Optional[int] = None
    buses: Optional[int] = None
    trucks: Optional[int] = None
    ambulances: Optional[int] = None


class TrafficStatsSummaryOut(BaseModel):
    camera_assignment: Optional[CameraAssignmentOut] = None
    active_session: Optional[MonitoringSessionOut] = None
    selected_session_id: Optional[int] = None
    sessions: List[MonitoringSessionOut] = Field(default_factory=list)
    intersection_id: Optional[int] = None
    traffic_light_id: Optional[int] = None
    period: str = "today"
    source_filter: str = "all"
    counting_mode: str = "frame_detection"
    live_counts: TrafficClassCountsOut
    cumulative_counts: TrafficClassCountsOut
    confirmed_ambulance_passages: int = 0
    detected_ambulances_count: int = 0
    active_emergency_count: int = 0
    last_updated_at: Optional[datetime] = None
    recent_events: List[TrafficStatRecentEventOut] = Field(default_factory=list)


class MapStateOut(BaseModel):
    server_time: datetime
    stale_ambulance_seconds: int
    ai_status: AIConnectionStatusOut
    traffic_lights: List[MapLightOut]
    roads: List[MapRoadOut]
    ambulances: List[MapAmbulanceOut]
    intersections: List[MapIntersectionOut]
    active_operations: List[EmergencyOperationOut]
    pedestrian_crossings: List[PedestrianCrossingOut] = Field(default_factory=list)
    passage_stats: Optional[PassageStatsOut] = None
    camera_assignment: Optional[CameraAssignmentOut] = None
    traffic_stats: Optional[TrafficStatsSummaryOut] = None


class SignalCameraInfoOut(BaseModel):
    camera_id: Optional[str] = None
    camera_name: Optional[str] = None
    is_assigned: bool = False
    assignment_version: Optional[int] = None
    assigned_at: Optional[datetime] = None
    last_detection_at: Optional[datetime] = None
    stream_status: str = "no_camera"  # no_camera | waiting | streaming | disconnected
    last_frame_at: Optional[datetime] = None
    seconds_since_last_frame: Optional[float] = None
    frame_seq: int = 0
    stream_url: Optional[str] = None


class SignalListItemOut(BaseModel):
    id: int
    name: str
    intersection_id: Optional[int] = None
    intersection_name: Optional[str] = None
    label: str
    state: str
    control_mode: str = "normal"
    remaining_seconds: Optional[int] = None
    is_emergency: bool = False
    passage_count: int = 0
    assigned_camera_id: Optional[str] = None
    camera_stream_status: str = "no_camera"


class SignalAmbulanceActivityOut(BaseModel):
    ambulance_id: int
    tracker_id: Optional[str] = None
    label: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    speed_kmh: Optional[float] = None
    heading: Optional[float] = None
    is_simulated: bool = False
    confidence: Optional[float] = None
    detected_at: Optional[datetime] = None
    emergency_status: str  # approaching | crossing | passed | queued | expired | detected
    operation_id: Optional[int] = None
    operation_status: Optional[str] = None
    signal_priority_active: bool = False
    confirmed_passage_at: Optional[datetime] = None
    distance_meters: Optional[float] = None


class SignalHistoryEventOut(BaseModel):
    id: str
    category: str  # signal_state | emergency | passage | traffic_stats | detection
    title: str
    details: str
    timestamp: datetime
    is_simulated: bool = False


class SignalDashboardOut(BaseModel):
    server_time: datetime
    signal: MapLightOut
    intersection_id: Optional[int] = None
    intersection_name: Optional[str] = None
    camera: SignalCameraInfoOut
    ai_status: AIConnectionStatusOut
    traffic_stats: TrafficStatsSummaryOut
    ambulances: List[SignalAmbulanceActivityOut] = Field(default_factory=list)
    passages: List[AmbulancePassageOut] = Field(default_factory=list)
    history: List[SignalHistoryEventOut] = Field(default_factory=list)
