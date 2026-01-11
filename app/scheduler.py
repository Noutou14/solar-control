"""Task scheduler for automated valve/VFD control."""

import json
import logging
import asyncio
from datetime import datetime
from typing import Optional
from concurrent.futures import ThreadPoolExecutor

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal, engine
from app.models import Schedule, Device, Valve, VFD, EventLog
from app.mesh.client import mesh_client

logger = logging.getLogger(__name__)
settings = get_settings()

# Thread pool for database operations
_db_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="scheduler_db")

# Configure job stores
jobstores = {
    "default": SQLAlchemyJobStore(engine=engine, tablename="apscheduler_jobs")
}

# Create scheduler
scheduler = AsyncIOScheduler(
    jobstores=jobstores,
    timezone=settings.timezone,
)


def parse_cron_expression(cron_expr: str) -> dict:
    """Parse cron expression into APScheduler trigger kwargs."""
    parts = cron_expr.split()

    if len(parts) == 5:
        # Standard cron: minute hour day month day_of_week
        return {
            "minute": parts[0],
            "hour": parts[1],
            "day": parts[2],
            "month": parts[3],
            "day_of_week": parts[4],
        }
    elif len(parts) == 6:
        # Extended cron with seconds
        return {
            "second": parts[0],
            "minute": parts[1],
            "hour": parts[2],
            "day": parts[3],
            "month": parts[4],
            "day_of_week": parts[5],
        }
    else:
        raise ValueError(f"Invalid cron expression: {cron_expr}")


def _sync_db_operation(operation_func):
    """Execute a synchronous database operation."""
    db = SessionLocal()
    try:
        return operation_func(db)
    finally:
        db.close()


async def _run_db_operation(operation_func):
    """Run a database operation in a thread pool to avoid blocking the event loop."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_db_executor, _sync_db_operation, operation_func)


async def execute_scheduled_action(schedule_id: int):
    """Execute a scheduled action."""

    def get_schedule_data(db: Session):
        """Get schedule and device data from database."""
        schedule = db.query(Schedule).filter(Schedule.id == schedule_id).first()
        if not schedule or not schedule.enabled:
            return None
        return {
            "id": schedule.id,
            "name": schedule.name,
            "action": schedule.action,
            "params": json.loads(schedule.action_params) if schedule.action_params else {},
            "device_id": schedule.device_id,
            "device_node_id": schedule.device.node_id if schedule.device else None,
        }

    schedule_data = await _run_db_operation(get_schedule_data)
    if not schedule_data:
        return

    action = schedule_data["action"]
    params = schedule_data["params"]
    node_id = schedule_data["device_node_id"]

    if not node_id:
        logger.error(f"Schedule {schedule_id}: Device has no node_id")
        return

    logger.info(f"Executing scheduled action: {schedule_data['name']} ({action})")

    success = False
    message = ""

    # Execute based on action type
    if action == "valve_open":
        channel = params.get("channel", 0)
        response = await mesh_client.valve_open(node_id, channel)
        success = response and response.ack
        message = "Valve opened" if success else "Failed to open valve"

    elif action == "valve_close":
        channel = params.get("channel", 0)
        response = await mesh_client.valve_close(node_id, channel)
        success = response and response.ack
        message = "Valve closed" if success else "Failed to close valve"

    elif action == "vfd_start":
        response = await mesh_client.vfd_start(node_id)
        success = response and response.ack
        message = "VFD started" if success else "Failed to start VFD"

    elif action == "vfd_stop":
        response = await mesh_client.vfd_stop(node_id)
        success = response and response.ack
        message = "VFD stopped" if success else "Failed to stop VFD"

    elif action == "vfd_set_freq":
        frequency = params.get("frequency", 50.0)
        response = await mesh_client.vfd_set_frequency(node_id, frequency)
        success = response and response.ack
        message = f"VFD frequency set to {frequency} Hz" if success else "Failed to set frequency"

    else:
        logger.warning(f"Unknown action: {action}")
        message = f"Unknown action: {action}"

    # Update database in thread pool
    def update_db(db: Session):
        """Update schedule last_run and log event."""
        schedule = db.query(Schedule).filter(Schedule.id == schedule_id).first()
        if schedule:
            schedule.last_run = datetime.utcnow()
            db.commit()

            event = EventLog(
                device_id=schedule.device_id,
                event_type=f"scheduled_{action}",
                details=f"{schedule.name}: {message}",
            )
            db.add(event)
            db.commit()

    await _run_db_operation(update_db)
    logger.info(f"Scheduled action completed: {message}")


def register_schedule(schedule: Schedule):
    """Register a schedule with the scheduler."""
    if not schedule.enabled:
        return

    try:
        trigger_kwargs = parse_cron_expression(schedule.cron_expression)
        trigger = CronTrigger(**trigger_kwargs, timezone=settings.timezone)

        job_id = f"schedule_{schedule.id}"

        scheduler.add_job(
            execute_scheduled_action,
            trigger=trigger,
            args=[schedule.id],
            id=job_id,
            replace_existing=True,
            name=schedule.name,
        )

        logger.info(f"Registered schedule: {schedule.name} (ID: {job_id})")

    except Exception as e:
        logger.error(f"Failed to register schedule {schedule.id}: {e}")


def update_schedule_job(schedule: Schedule):
    """Update an existing scheduled job."""
    job_id = f"schedule_{schedule.id}"

    # Remove existing job
    try:
        scheduler.remove_job(job_id)
    except Exception:
        pass

    # Re-register if enabled
    if schedule.enabled:
        register_schedule(schedule)


def remove_schedule(schedule_id: int):
    """Remove a scheduled job."""
    job_id = f"schedule_{schedule_id}"
    try:
        scheduler.remove_job(job_id)
        logger.info(f"Removed schedule job: {job_id}")
    except Exception as e:
        logger.warning(f"Failed to remove schedule job {job_id}: {e}")


def load_schedules():
    """Load all schedules from database on startup."""
    db = SessionLocal()
    try:
        schedules = db.query(Schedule).filter(Schedule.enabled == True).all()
        for schedule in schedules:
            register_schedule(schedule)
        logger.info(f"Loaded {len(schedules)} schedules from database")
    finally:
        db.close()


# Register startup event to load schedules
def on_scheduler_start():
    """Called when scheduler starts."""
    load_schedules()


scheduler.add_listener(
    lambda event: on_scheduler_start(),
    mask=1  # EVENT_SCHEDULER_STARTED
)
