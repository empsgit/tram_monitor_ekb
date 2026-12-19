"""FastAPI application entry point."""

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from sqlalchemy import text

from app.api import diagnostics, routes, stops, vehicles, ws
from app.core.broadcaster import Broadcaster
from app.core.ettu_client import EttuClient
from app.core.scheduler import create_scheduler
from app.core.vehicle_tracker import VehicleTracker
from app.config import settings
from app.db.session import async_session, engine
from app.models.base import Base
from app.models import tables  # noqa: F401

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown."""
    # Create tables if they don't exist
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Migrate: add direction column to stops if missing (existing DBs)
        await conn.execute(
            text("ALTER TABLE stops ADD COLUMN IF NOT EXISTS direction VARCHAR(255) NOT NULL DEFAULT ''")
        )

    # Initialize services
    ettu = EttuClient()
    broadcaster = Broadcaster()
    await broadcaster.connect()

    tracker = VehicleTracker(ettu, broadcaster, async_session)

    # Wire up API modules
    ws.broadcaster = broadcaster
    ws.tracker = tracker
    vehicles.tracker = tracker
    stops.tracker = tracker
    routes.tracker = tracker
    diagnostics.tracker = tracker

    # Load initial routes and stops (retry up to 3 times on failure)
    loaded = False
    for attempt in range(3):
        try:
            await tracker.load_routes_and_stops()
            if tracker._route_num_to_id:
                loaded = True
                break
            else:
                logger.warning("Initial load returned 0 routes (attempt %d/3), retrying in 10s", attempt + 1)
                await asyncio.sleep(10)
        except Exception:
            logger.exception("Failed to load routes/stops (attempt %d/3), retrying in 10s", attempt + 1)
            await asyncio.sleep(10)

    if not loaded:
        logger.error("Could not load routes after 3 attempts - will keep retrying via scheduler")

    await tracker.maintain_history()
    await tracker.restore_calibration()

    # Start scheduler
    scheduler = create_scheduler(tracker)
    scheduler.start()
    logger.info("Tram Monitor started - polling ETTU every %ds", 10)

    yield

    # Shutdown
    scheduler.shutdown(wait=False)
    await ettu.close()
    await broadcaster.close()
    await engine.dispose()
    logger.info("Tram Monitor shut down")


app = FastAPI(
    title="Yekaterinburg Tram Monitor",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes.router)
app.include_router(stops.router)
app.include_router(vehicles.router)
app.include_router(diagnostics.router)
app.include_router(ws.router)


@app.get("/api/health")
async def health():
    redis_ok = bool(ws.broadcaster and await ws.broadcaster.is_healthy())
    try:
        async with async_session() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=2)
        database_ok = True
    except Exception:
        database_ok = False
    healthy = redis_ok and database_ok
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={
            "status": "ok" if healthy else "degraded",
            "redis": redis_ok,
            "database": database_ok,
            "history_recording_enabled": settings.history_recording_enabled,
        },
    )
