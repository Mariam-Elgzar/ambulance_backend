"""
kafka_client.py
===============
Producer + Consumer لـ Kafka.

- Producer: يبعت تحديثات الإشارات/الإسعاف للـ traffic.updates
- Consumer: يستقبل events من الـ AI على ambulance.events
"""
import asyncio
import json
from typing import Set
from datetime import datetime, timezone
from aiokafka import AIOKafkaProducer, AIOKafkaConsumer
from sqlalchemy.orm import Session

from .config import settings
from .database import SessionLocal
from . import models
from .traffic_logic import (
    register_ambulance,
    on_ambulance_moved,
    update_road_congestion,
)


sse_subscribers: Set[asyncio.Queue] = set()
# ============================================================
# Producer
# ============================================================
_producer: AIOKafkaProducer | None = None


async def start_producer():
    global _producer
    _producer = AIOKafkaProducer(
        bootstrap_servers=settings.KAFKA_BOOTSTRAP,
        value_serializer=lambda v: json.dumps(v, default=str).encode("utf-8"),
    )
    await _producer.start()
    print("✅ Kafka producer started")


async def stop_producer():
    global _producer
    if _producer:
        await _producer.stop()
        _producer = None
        print("🛑 Kafka producer stopped")


async def publish_traffic_update(payload: dict):
    if _producer is None:
        print("⚠️ Producer not started, skipping publish")
        return
    payload["published_at"] = datetime.now(timezone.utc).isoformat()
    await _producer.send_and_wait(settings.KAFKA_TOPIC_TRAFFIC_UPDATES, payload)
    
    # ✨ جديد: ابعت التحديث لكل الـ SSE Subscribers
    for queue in list(sse_subscribers):
        await queue.put(payload)


# ============================================================
# Consumer
# ============================================================
async def _handle_ambulance_event(data: dict, db: Session):
    """
    معالجة event من الـ AI:
    1. سجّل الإسعاف
    2. شوف أقرب إشارة وافتحها
    3. ابعت تحديث للفرونت
    """
    try:
        plate = data["plate_number"]
        lat = float(data["latitude"])
        lng = float(data["longitude"])
    except KeyError as e:
        print(f"⚠️ Missing field in event: {e}")
        return
    # 1. سجّل/حدّث الإسعاف
    amb = register_ambulance(
        plate=plate, lat=lat, lng=lng,
        is_simulated=False, db=db,
    )

    # 2. شوف الإشارات
    traffic_action = on_ambulance_moved(amb, db)

    # 3. ابعت تحديث للفرونت
    await publish_traffic_update({
        "type": "ambulance_event",
        "ambulance": {
            "plate": plate,
            "lat": lat,
            "lng": lng,
            "confidence": data.get("confidence"),
        },
        "traffic_action": traffic_action,
    })

    print(f"✅ Processed event: {plate} → {traffic_action}")


async def consume_ambulance_events():
    """حلقة استهلاك Kafka — تفضل شغالة طول عمر السيرفر."""
    consumer = AIOKafkaConsumer(
        settings.KAFKA_TOPIC_AMBULANCE_EVENTS,
        bootstrap_servers=settings.KAFKA_BOOTSTRAP,
        group_id=settings.KAFKA_GROUP_ID,
        value_deserializer=lambda v: json.loads(v.decode("utf-8")),
        auto_offset_reset="latest",
    )
    
    try:
        await consumer.start()
        print("✅ Kafka consumer started")
        
        async for msg in consumer:
            data = msg.value
            db = SessionLocal()
            try:
                await _handle_ambulance_event(data, db)
            except Exception as e:
                print(f"❌ Error handling event: {e}")
            finally:
                db.close()
                
    except asyncio.CancelledError:
        print("🛑 Kafka consumer cancelled")
    except Exception as e:
        print(f"❌ Kafka consumer error: {e}")
    finally:
        try:
            await consumer.stop()
        except Exception:
            pass
        print("🛑 Kafka consumer stopped")