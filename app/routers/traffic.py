import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from typing import Optional

from ..kafka_client import sse_subscribers
from ..database import get_db
from .. import models, schemas, auth
from ..traffic_logic import (
    handle_ambulance_approaching,
    on_ambulance_moved,
    register_ambulance,
    update_road_congestion,
    find_nearest_traffic_light,
    reset_light_to_default,
    get_green_time_by_hour,
)

router = APIRouter(prefix="/traffic", tags=["Traffic"])

@router.get("/stream")
async def traffic_stream(request: Request):
    """
    SSE Endpoint: بيفتح اتصال دائم ويبعت التحديثات للفرونت.
    """
    queue = asyncio.Queue()
    sse_subscribers.add(queue)

    async def event_generator():
        try:
            while True:
                # استنى أي تحديث جديد
                data = await queue.get()
                # صيغة الـ SSE: data: <json>\n\n
                yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            sse_subscribers.remove(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"  # مهم للنشر على سيرفرات زي Nginx
        }
    )


@router.get("/map")
def get_map_state(db: Session = Depends(get_db)):
    lights = db.query(models.TrafficLight).all()
    roads = db.query(models.Road).all()
    
    return {
        "traffic_lights": [
            {
                "id": l.id,
                "name": l.name,
                "lat": l.latitude,
                "lng": l.longitude,
                "state": l.current_state,
                "green_seconds": l.current_green_seconds,
                "congestion": l.congestion_level,
                "is_emergency": l.is_emergency_override
            }
            for l in lights
        ],
        "roads": [
            {
                "id": r.id,
                "name": r.name,
                "congestion": r.congestion_level,
                "color": "red" if r.congestion_level == "high" else ("orange" if r.congestion_level == "medium" else "green")
            }
            for r in roads
        ]
    }