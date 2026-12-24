import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import session_scope
from .kafka_client import (
    consume_ambulance_events,
    publish_many,
    start_producer,
    stop_producer,
)
from .logging_config import logger
from .migrations import run_migrations
from .realtime import ai_monitor, camera_frame_hub
from .routers import ai_ingest, events, traffic, users
from .services.notification_service import log_system_event
from .services.traffic_service import (
    reconcile_intersections_on_startup,
    simulate_ambulance_movement,
    tick_traffic_lights,
    traffic_critical_section,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_migrations()

    with traffic_critical_section():
        with session_scope() as db:
            recovery_events = reconcile_intersections_on_startup(db)

    await start_producer()
    await publish_many(recovery_events)
    consumer_task = asyncio.create_task(consume_ambulance_events())

    # Optional startup sync to remote SQL Server (disabled by default to avoid blocking startup/tests)
    async def run_sync_once():
        try:
            from sync_all import sync_all as sync_all_func
            logger.info("Starting initial sync to SQL Server...")
            await asyncio.to_thread(sync_all_func)
            logger.info("Initial SQL Server sync complete")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("Initial SQL Server sync skipped/failed: %s", e)

    sync_task = (
        asyncio.create_task(run_sync_once())
        if settings.SQLSERVER_SYNC_ON_STARTUP and settings.ENVIRONMENT != "test"
        else None
    )

    # 2. تعريف دالة المحاكاة
    async def simulation_loop():
        while True:
            try:
                with traffic_critical_section():
                    with session_scope() as db:
                        sim_events = simulate_ambulance_movement(db)
                await publish_many(sim_events)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Simulation loop error: %s", exc)
            await asyncio.sleep(2)

    sim_task = (
        asyncio.create_task(simulation_loop()) if settings.ENABLE_SIMULATION else None
    )

    # 3. تعريف دالة تحديث الإشارات
    async def light_ticker_loop():
        while True:
            try:
                events_to_publish = []
                with traffic_critical_section():
                    with session_scope() as db:
                        events_to_publish.extend(tick_traffic_lights(db))
                        if ai_monitor.check_timeout() == "offline":
                            log_system_event(
                                db,
                                level="ERROR",
                                category="ai_health",
                                message="AI model connection timed out (no detections or heartbeats received)",
                                details=f"Last seen at: {ai_monitor.last_seen_at}",
                                notify_admin=True,
                            )
                            events_to_publish.append(
                                {
                                    "type": "ai_connection_status",
                                    "status": "offline",
                                    "last_seen_at": (
                                        ai_monitor.last_seen_at.isoformat()
                                        if ai_monitor.last_seen_at
                                        else None
                                    ),
                                }
                            )
                events_to_publish.extend(camera_frame_hub.check_timeouts())
                await publish_many(events_to_publish)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Light ticker loop error: %s", exc)
            await asyncio.sleep(1)

    ticker_task = asyncio.create_task(light_ticker_loop())
    logger.info("Background tasks started (simulation=%s)", settings.ENABLE_SIMULATION)

    try:
        yield
    finally:
        logger.info("Shutting down background tasks...")

        tasks = [
            task for task in
            [sim_task, consumer_task, ticker_task, sync_task]
            if task is not None
        ]

        try:
            # Cancel all background tasks together
            for task in tasks:
                if not task.done():
                    task.cancel()

            # Wait for all tasks concurrently, with a timeout
            if tasks:
                try:
                    results = await asyncio.wait_for(
                        asyncio.gather(*tasks, return_exceptions=True),
                        timeout=10.0,
                    )

                    for result in results:
                        if isinstance(result, Exception) and not isinstance(
                            result, asyncio.CancelledError
                        ):
                            logger.error(
                                "Background task shutdown error: %s", result
                            )

                except asyncio.TimeoutError:
                    logger.error(
                        "Background tasks did not stop within 10 seconds"
                    )

        finally:
            # Always attempt to close Kafka producer
            try:
                await asyncio.wait_for(stop_producer(), timeout=5.0)
            except asyncio.TimeoutError:
                logger.error("Kafka producer shutdown timed out")
            except Exception:
                logger.exception("Kafka producer shutdown failed")

            logger.info("Background tasks shutdown completed")


app = FastAPI(
    title="Ambulance AI Backend",
    version="2.1.0",
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    logger.warning(
        "422 Validation error on %s %s: %s",
        request.method,
        request.url.path,
        exc.errors(),
    )
    return await request_validation_exception_handler(request, exc)

# ============================================================
# CORS
# ============================================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# ============================================================
# Static Uploads
# ============================================================
os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=settings.UPLOAD_DIR), name="uploads")

# ============================================================
# Routers
# ============================================================
app.include_router(users.router)
app.include_router(events.router)
app.include_router(traffic.router)
app.include_router(ai_ingest.router)


@app.get("/")
def root():
    return {"message": "Ambulance AI Backend is working", "version": "2.1.0"}