from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy.orm import Session
from datetime import datetime
from typing import Optional

from ..database import get_db
from .. import models, schemas
from ..config import settings
from ..traffic_logic import (
    register_ambulance,
    on_ambulance_moved,
    update_road_congestion,
    find_nearest_traffic_light,
)
from ..kafka_client import publish_traffic_update

router = APIRouter(prefix="/ai", tags=["AI Integration"])

# دالة التحقق من الـ API Key
def verify_ai_key(x_api_key: str = Header(..., alias="X-API-Key")):
    if x_api_key != settings.AI_API_KEY:
        raise HTTPException(status_code=401, detail="Invalid AI API key")
    return True


# ============================================================
# 1. استقبال Event كامل (JSON) من الموديل
# ============================================================
@router.post("/events", response_model=schemas.AIEventOut)
async def receive_ai_event(
    payload: schemas.AIEventIn,
    db: Session = Depends(get_db),
    _: bool = Depends(verify_ai_key),
):
    # 1. سجل/حدث الإسعاف
    amb = register_ambulance(
        plate=payload.plate_number,
        lat=payload.latitude,
        lng=payload.longitude,
        is_simulated=False,
        db=db,
    )

    # 2. حدد الإشارة اللي هتفتح (أو متفتحش لو مفيش)
    traffic_action = on_ambulance_moved(amb, db)

    # 3. سجل الحدث في جدول AmbulanceEvent
    event = models.AmbulanceEvent(
        location_name=payload.location_name,
        latitude=payload.latitude,
        longitude=payload.longitude,
        confidence=payload.confidence,
        user_id=None,  # أو AI user id لو حبيتي
    )
    db.add(event)
    db.commit()
    db.refresh(event)

    # 4. جهز الرد
    response = schemas.AIEventOut(
        status="success",
        event_id=event.id,  # ← ضفنا الـ event_id هنا
        ambulance_id=amb.id,
        traffic_action=traffic_action if traffic_action else None,
        message="Event processed",
    )

    # 5. ابعت التحديث للفرونت عبر Kafka (في الخلفية)
    try:
        await publish_traffic_update({
            "type": "ambulance_event",
            "ambulance": {
                "plate": amb.plate_number,
                "lat": amb.latitude,
                "lng": amb.longitude,
                "confidence": payload.confidence,
            },
            "traffic_action": traffic_action,
        })
    except Exception as e:
        print(f"⚠️ Kafka publish failed: {e}")

    return response


# ============================================================
# 2. تحديث موقع إسعاف فقط (خفيف)
# ============================================================
@router.post("/ambulances/{plate}/location", response_model=schemas.AILocationOut)
async def update_ambulance_location(
    plate: str,
    payload: schemas.AILocationIn,
    db: Session = Depends(get_db),
    _: bool = Depends(verify_ai_key),
):
    amb = db.query(models.Ambulance).filter(
        models.Ambulance.plate_number == plate
    ).first()

    if not amb:
        raise HTTPException(status_code=404, detail="Ambulance not found")

    amb.latitude = payload.latitude
    amb.longitude = payload.longitude
    if payload.speed_kmh is not None:
        amb.speed_kmh = payload.speed_kmh
    if payload.heading is not None:
        amb.heading = payload.heading
    amb.last_seen = datetime.utcnow()
    db.commit()

    # دور على أقرب إشارة (للعلم بس، بدون تعديل)
    nearest = find_nearest_traffic_light(
        payload.latitude, payload.longitude, db, max_distance_meters=300
    )

    return schemas.AILocationOut(
        status="success",
        ambulance_id=amb.id,
        updated=True,
        nearest_light=nearest.name if nearest else None,
        light_state=nearest.current_state if nearest else None,
    )


# ============================================================
# 3. تحديث زحمة طريق
# ============================================================
@router.post("/roads/{road_id}/congestion", response_model=schemas.AICongestionOut)
async def report_congestion(
    road_id: int,
    payload: schemas.AICongestionIn,
    db: Session = Depends(get_db),
    _: bool = Depends(verify_ai_key),
):
    result = update_road_congestion(road_id, payload.congestion_level, db)
    if not result:
        raise HTTPException(status_code=404, detail="Road not found")

    return schemas.AICongestionOut(
        status="success",
        road_id=result["road_id"],
        congestion_level=result["congestion_level"],
        color=result["color"],
    )


# ============================================================
# 4. Health check للـ AI
# ============================================================
@router.get("/health")
async def ai_health(
    db: Session = Depends(get_db),
    _: bool = Depends(verify_ai_key),
):
    return {
        "status": "ok",
        "server_time": datetime.utcnow().isoformat() + "Z",
        "ambulances_count": db.query(models.Ambulance).count(),
        "lights_count": db.query(models.TrafficLight).count(),
    }