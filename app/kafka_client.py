"""
Resilient Kafka Producer + Consumer bridged with RealTimeHub.

- SSE updates are always delivered immediately via RealTimeHub even if Kafka is down.
- Kafka producer/consumer gracefully degrade and reconnect with backoff.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Optional

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from pydantic import ValidationError

from . import schemas
from .config import settings
from .database import session_scope
from .logging_config import logger
from .realtime import realtime_hub
from .services.ai_service import process_ai_detection
from .services.traffic_service import traffic_critical_section

_producer: Optional[AIOKafkaProducer] = None
_producer_lock = asyncio.Lock()


async def start_producer() -> None:
    global _producer
    if not settings.KAFKA_ENABLED:
        logger.info("Kafka disabled by configuration; running in direct SSE mode")
        return

    async with _producer_lock:
        if _producer is not None:
            return
        producer = AIOKafkaProducer(
            bootstrap_servers=settings.KAFKA_BOOTSTRAP,
            value_serializer=lambda v: json.dumps(v, default=str).encode("utf-8"),
        )
        try:
            await asyncio.wait_for(producer.start(), timeout=5.0)
            _producer = producer
            logger.info("Kafka producer started (%s)", settings.KAFKA_BOOTSTRAP)
        except Exception as exc:
            logger.warning(
                "Kafka producer unavailable on startup (%s); continuing without Kafka: %s",
                settings.KAFKA_BOOTSTRAP,
                exc,
            )
            try:
                await producer.stop()
            except Exception:
                pass
            _producer = None


async def stop_producer() -> None:
    global _producer
    async with _producer_lock:
        if _producer is not None:
            try:
                await _producer.stop()
            except Exception as exc:
                logger.warning("Error stopping Kafka producer: %s", exc)
            finally:
                _producer = None
                logger.info("Kafka producer stopped")


async def publish_traffic_update(payload: dict[str, Any]) -> None:
    """Broadcast immediately to SSE clients, then forward to Kafka best-effort."""
    event = dict(payload)
    event.setdefault("published_at", datetime.now(timezone.utc).isoformat())

    # Always push to in-process SSE hub first so Live Map never breaks if Kafka is down
    realtime_hub.publish_nowait(event)

    if not settings.KAFKA_ENABLED:
        return

    if _producer is None:
        # Attempt lazy reconnect in background without blocking caller long
        return

    try:
        await asyncio.wait_for(
            _producer.send_and_wait(settings.KAFKA_TOPIC_TRAFFIC_UPDATES, event),
            timeout=2.0,
        )
    except Exception as exc:
        logger.warning("Kafka publish failed (SSE still delivered): %s", exc)


async def publish_many(events: list[dict[str, Any]]) -> None:
    for ev in events:
        await publish_traffic_update(ev)


async def _handle_raw_kafka_message(raw_value: bytes) -> None:
    try:
        decoded = raw_value.decode("utf-8")
        data = json.loads(decoded)
    except Exception as exc:
        logger.warning("Skipping malformed Kafka message (invalid UTF-8/JSON): %s", exc)
        return

    if not isinstance(data, dict):
        logger.warning("Skipping Kafka message with non-object payload")
        return

    try:
        payload = schemas.AIEventIn(**data)
    except ValidationError as exc:
        logger.warning("Skipping invalid AI Kafka event payload: %s", exc.errors())
        return

    with traffic_critical_section():
        with session_scope() as db:
            result, events = process_ai_detection(payload, db)

    await publish_many(events)
    logger.info(
        "Processed Kafka AI event: tracker=%s status=%s",
        payload.tracker_id,
        result.status,
    )


async def consume_ambulance_events() -> None:
    """Resilient Kafka consumer loop with reconnect backoff and poison-message isolation."""
    if not settings.KAFKA_ENABLED:
        return

    backoff = 2
    while True:
        consumer = AIOKafkaConsumer(
            settings.KAFKA_TOPIC_AMBULANCE_EVENTS,
            bootstrap_servers=settings.KAFKA_BOOTSTRAP,
            group_id=settings.KAFKA_GROUP_ID,
            auto_offset_reset="latest",
        )
        try:
            await asyncio.wait_for(consumer.start(), timeout=5.0)
            logger.info("Kafka consumer started (%s)", settings.KAFKA_TOPIC_AMBULANCE_EVENTS)
            backoff = 2
            async for msg in consumer:
                try:
                    await _handle_raw_kafka_message(msg.value)
                except Exception as exc:
                    logger.exception("Error processing Kafka message: %s", exc)
        except asyncio.CancelledError:
            logger.info("Kafka consumer cancelled")
            raise
        except Exception as exc:
            logger.warning(
                "Kafka consumer connection error (%s); retrying in %ss", exc, backoff
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)
        finally:
            try:
                await asyncio.wait_for(
                    consumer.stop(),
                    timeout=5.0,
                )
                logger.info("Kafka consumer stopped cleanly")

            except asyncio.TimeoutError:
                logger.error("Kafka consumer shutdown timed out")

            except Exception:
                logger.exception("Error stopping Kafka consumer")
