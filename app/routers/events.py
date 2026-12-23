from typing import Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from .. import auth, models, schemas
from ..database import get_db
from ..services.ai_service import save_validated_image

router = APIRouter(prefix="/events", tags=["Ambulance Events"])


@router.post("/", response_model=schemas.EventOut, status_code=201)
async def create_event(
    location_name: Optional[str] = Form(None),
    latitude: Optional[float] = Form(None),
    longitude: Optional[float] = Form(None),
    confidence: Optional[float] = Form(None),
    image: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        raise HTTPException(status_code=422, detail="latitude must be between -90 and 90")
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        raise HTTPException(status_code=422, detail="longitude must be between -180 and 180")
    if confidence is not None and not (0.0 <= confidence <= 1.0):
        raise HTTPException(status_code=422, detail="confidence must be between 0 and 1")

    image_path = None
    if image is not None and image.filename:
        image_path = await save_validated_image(image)

    event = models.AmbulanceEvent(
        location_name=location_name.strip() if location_name else None,
        latitude=latitude,
        longitude=longitude,
        confidence=confidence,
        image_path=image_path,
        user_id=current_user.id,
    )
    db.add(event)
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(event)
    return event


@router.get("/", response_model=list[schemas.EventOut])
def list_events(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    q = db.query(models.AmbulanceEvent)
    if current_user.role != "admin":
        q = q.filter(models.AmbulanceEvent.user_id == current_user.id)
    return (
        q.order_by(models.AmbulanceEvent.timestamp.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
