import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from .database import engine, Base, SessionLocal
from .routers import users, events, reports, traffic, ai_ingest

# ✨ ضفنا tick_traffic_lights هنا
from .traffic_logic import simulate_ambulance_movement, tick_traffic_lights

from .kafka_client import (
    start_producer, stop_producer, consume_ambulance_events
)

# اعمل الجداول
Base.metadata.create_all(bind=engine)


# ============================================================
# Background task: محاكاة حركة الإسعافات + تحديث الإشارات
# ============================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Kafka producer
    await start_producer()

    # 2. Kafka consumer (شغل في background)
    consumer_task = asyncio.create_task(consume_ambulance_events())

    # 3. محاكاة الإسعافات (background task)
    async def simulation_loop():
        while True:
            db = SessionLocal()
            try:
                simulate_ambulance_movement(db)
            except Exception as e:
                print(f"[simulation error] {e}")
            finally:
                db.close()
            await asyncio.sleep(2)

    sim_task = asyncio.create_task(simulation_loop())

    # 4. تحديث الإشارات (أخضر ← أصفر ← أحمر)
    async def light_ticker_loop():
        while True:
            db = SessionLocal()
            try:
                tick_traffic_lights(db)
            except Exception as e:
                print(f"[light ticker error] {e}")
            finally:
                db.close()
            await asyncio.sleep(1)

    ticker_task = asyncio.create_task(light_ticker_loop())

    print("✅ Background tasks started")
    yield

    # shutdown
    sim_task.cancel()
    consumer_task.cancel()
    ticker_task.cancel()       # ✨ إلغاء الـ ticker_task
    await stop_producer()
    print("🛑 Background tasks stopped")

app = FastAPI(
    title="Ambulance AI Backend",
    version="1.0.0",
    lifespan=lifespan,
)

# ============================================================
# CORS
# ============================================================
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# ============================================================
# Uploads
# ============================================================
os.makedirs("uploads", exist_ok=True)
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

# ============================================================
# Routers
# ============================================================
app.include_router(users.router)
app.include_router(events.router)
app.include_router(reports.router)
app.include_router(traffic.router)      
app.include_router(ai_ingest.router) 

@app.get("/")
def root():
    return {"message": "Ambulance AI Backend is working"}