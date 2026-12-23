from sqlalchemy import Column, Integer, String, DateTime, Float, ForeignKey
from sqlalchemy.orm import relationship
from datetime import datetime
from .database import Base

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
    timestamp = Column(DateTime, default=datetime.utcnow)  # time of pass
    location_name = Column(String, nullable=True)          # location name 
    latitude = Column(Float, nullable=True)                # latitude
    longitude = Column(Float, nullable=True)               # longitude
    image_path = Column(String, nullable=True)             # picture path
    confidence = Column(Float, nullable=True)              # confidence (1,0)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)

    reported_by = relationship("User", back_populates="events")