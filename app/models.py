from sqlalchemy import Column, Integer, String, DateTime, Float, ForeignKey, Boolean
from sqlalchemy.orm import relationship
from datetime import datetime
from .database import Base


# ============================================================
# Users & Events (الموجود)
# ============================================================
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    full_name = Column(String, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=False)
    role = Column(String, default="user")  # "user" or "admin"
    created_at = Column(DateTime, default=datetime.utcnow)

    events = relationship("AmbulanceEvent", back_populates="reported_by")


class AmbulanceEvent(Base):
    __tablename__ = "ambulance_events"

    id = Column(Integer, primary_key=True, index=True)
    timestamp = Column(DateTime, default=datetime.utcnow)
    location_name = Column(String, nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    image_path = Column(String, nullable=True)
    confidence = Column(Float, nullable=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    reported_by = relationship("User", back_populates="events")


# ============================================================
# Traffic Lights
# ============================================================
class TrafficLight(Base):
    __tablename__ = "traffic_lights"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    current_state = Column(String, default="red")   # red / green / yellow
    default_green_seconds = Column(Integer, default=60)
    current_green_seconds = Column(Integer, default=60)
    is_emergency_override = Column(Boolean, default=False)
    congestion_level = Column(String, default="low")  # low / medium / high
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================
# Roads
# ============================================================
class Road(Base):
    __tablename__ = "roads"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    traffic_light_id = Column(Integer, ForeignKey("traffic_lights.id"), nullable=True)
    congestion_level = Column(String, default="low")  # low / medium / high
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# ============================================================
# Ambulances
# ============================================================
class Ambulance(Base):
    __tablename__ = "ambulances"

    id = Column(Integer, primary_key=True)
    plate_number = Column(String, unique=True, nullable=False)
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    status = Column(String, default="available")      # available / en_route / on_scene
    speed_kmh = Column(Float, default=0)
    heading = Column(Float, default=0)                # 0-360
    road_id = Column(Integer, ForeignKey("roads.id"), nullable=True)
    is_simulated = Column(Boolean, default=False)
    last_seen = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)


# ============================================================
# Intersections
# ============================================================
class Intersection(Base):
    __tablename__ = "intersections"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)

    lights = relationship("IntersectionLight", back_populates="intersection")


class IntersectionLight(Base):
    __tablename__ = "intersection_lights"

    intersection_id = Column(Integer, ForeignKey("intersections.id"), primary_key=True)
    traffic_light_id = Column(Integer, ForeignKey("traffic_lights.id"), primary_key=True)

    intersection = relationship("Intersection", back_populates="lights")