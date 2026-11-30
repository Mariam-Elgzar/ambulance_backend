from pydantic import BaseModel, EmailStr, Field, field_validator
from datetime import datetime
from typing import Optional

# ---------- User Schemas ----------
class UserCreate(BaseModel):
    full_name: str = Field(..., min_length=3, max_length=50)
    email: EmailStr
    password: str = Field(..., min_length=6, max_length=64)

    @field_validator("full_name")
    @classmethod
    def name_not_empty(cls, v):
        if not v.strip():
            raise ValueError("invalid name")
        return v.strip()

    @field_validator("password")
    @classmethod
    def password_strength(cls, v):
        if v.isdigit() or v.isalpha():
            raise ValueError("password must be contain Letters and Numbers")
        return v


class UserLogin(BaseModel):
    email: EmailStr
    password: str


class UserOut(BaseModel):
    id: int
    full_name: str
    email: EmailStr
    role: str
    created_at: datetime

    class Config:
        from_attributes = True


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ---------- Ambulance Event Schemas ----------
class EventCreate(BaseModel):
    location_name: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    confidence: Optional[float] = Field(None, ge=0, le=1)


class EventOut(BaseModel):
    id: int
    timestamp: datetime
    location_name: Optional[str]
    latitude: Optional[float]
    longitude: Optional[float]
    image_path: Optional[str]
    confidence: Optional[float]

    class Config:
        from_attributes = True