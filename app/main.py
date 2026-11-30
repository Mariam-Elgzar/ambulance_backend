from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import os

from .database import engine, Base
from .routers import users, events, reports

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Ambulance AI Backend", version="1.0.0")

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

# upload
os.makedirs("uploads", exist_ok=True)
app.mount("/uploads", StaticFiles(directory="uploads"), name="uploads")

# add routers
app.include_router(users.router)
app.include_router(events.router)
app.include_router(reports.router)


@app.get("/")
def root():
    return {"message": "Ambulance AI Backend is working"}