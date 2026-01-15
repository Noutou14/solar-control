"""FastAPI application entry point."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import RedirectResponse

from app.config import get_settings
from app.database import init_db
from app.api.routes import router as api_router
from app.mesh.client import mesh_client
from app.mesh.handlers import response_handler
from app.scheduler import scheduler

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan events."""
    # Startup
    init_db()

    # Start response handler cleanup task
    await response_handler.start()

    # Start Meshtastic client in background
    asyncio.create_task(mesh_client.connect())

    # Start scheduler
    scheduler.start()

    yield

    # Shutdown
    scheduler.shutdown()
    await mesh_client.disconnect()
    await response_handler.stop()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

# Mount static files
app.mount("/static", StaticFiles(directory="app/static"), name="static")

# Templates
templates = Jinja2Templates(directory="app/templates")

# Include API routes
app.include_router(api_router, prefix="/api")


@app.get("/")
async def root(request: Request):
    """Redirect to dashboard or login."""
    return RedirectResponse(url="/dashboard")


@app.get("/login")
async def login_page(request: Request):
    """Render login page."""
    return templates.TemplateResponse("login.html", {"request": request})


@app.get("/dashboard")
async def dashboard_page(request: Request):
    """Render dashboard page."""
    return templates.TemplateResponse("dashboard.html", {"request": request})


@app.get("/valves")
async def valves_page(request: Request):
    """Render valves control page."""
    return templates.TemplateResponse("valves.html", {"request": request})


@app.get("/vfds")
async def vfds_page(request: Request):
    """Render VFD control page."""
    return templates.TemplateResponse("vfds.html", {"request": request})


@app.get("/schedules")
async def schedules_page(request: Request):
    """Render schedules page."""
    return templates.TemplateResponse("schedules.html", {"request": request})


@app.get("/logs")
async def logs_page(request: Request):
    """Render event logs page."""
    return templates.TemplateResponse("logs.html", {"request": request})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=settings.debug)
