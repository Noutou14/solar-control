"""API route definitions."""

import json
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.auth import authenticate_user, create_user, user_exists, create_access_token
from app.models import User, Device, Valve, VFD, Schedule, EventLog, DeviceType, ValveState
from app.api.deps import get_current_user, require_admin
from app.api.schemas import (
    LoginRequest, LoginResponse, SetupRequest, UserResponse,
    DeviceCreate, DeviceUpdate, DeviceResponse,
    ValveCreate, ValveResponse, ValveAction,
    VFDCreate, VFDResponse, VFDFrequencySet,
    ScheduleCreate, ScheduleUpdate, ScheduleResponse,
    EventLogResponse, EventLogList, CommandResponse,
)
from app.mesh.client import mesh_client

router = APIRouter()


# ============== Auth Routes ==============

@router.get("/auth/setup-required")
async def check_setup_required(db: Session = Depends(get_db)):
    """Check if initial setup is required (no users exist)."""
    return {"setup_required": not user_exists(db)}


@router.post("/auth/setup", response_model=LoginResponse)
async def initial_setup(
    request: SetupRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    """Create initial admin user (only works if no users exist)."""
    if user_exists(db):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Setup already completed",
        )

    user = create_user(db, request.username, request.password, is_admin=True)
    token = create_access_token(data={"sub": user.username})

    # Set cookie
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=86400,  # 24 hours
    )

    return LoginResponse(
        access_token=token,
        username=user.username,
        is_admin=user.is_admin,
    )


@router.post("/auth/login", response_model=LoginResponse)
async def login(
    request: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    """Authenticate and get access token."""
    user = authenticate_user(db, request.username, request.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    token = create_access_token(data={"sub": user.username})

    # Set cookie
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        secure=True,
        samesite="lax",
        max_age=86400,
    )

    return LoginResponse(
        access_token=token,
        username=user.username,
        is_admin=user.is_admin,
    )


@router.post("/auth/logout")
async def logout(response: Response):
    """Clear authentication cookie."""
    response.delete_cookie("access_token")
    return {"message": "Logged out"}


@router.get("/auth/me", response_model=UserResponse)
async def get_current_user_info(current_user: User = Depends(get_current_user)):
    """Get current user info."""
    return current_user


# ============== Device Routes ==============

@router.get("/devices", response_model=List[DeviceResponse])
async def list_devices(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all registered devices."""
    devices = db.query(Device).all()
    return devices


@router.post("/devices", response_model=DeviceResponse)
async def create_device(
    device: DeviceCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Register a new device."""
    # Check if node_id already exists
    existing = db.query(Device).filter(Device.node_id == device.node_id).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Device with this node_id already exists",
        )

    db_device = Device(
        name=device.name,
        node_id=device.node_id,
        device_type=device.device_type,
    )
    db.add(db_device)
    db.commit()
    db.refresh(db_device)

    # Log event
    log_event(db, db_device.id, "device_registered", f"Device {device.name} registered")

    return db_device


@router.get("/devices/{device_id}", response_model=DeviceResponse)
async def get_device(
    device_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get device by ID."""
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@router.delete("/devices/{device_id}")
async def delete_device(
    device_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Delete a device (admin only)."""
    device = db.query(Device).filter(Device.id == device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    db.delete(device)
    db.commit()
    return {"message": "Device deleted"}


# ============== Valve Routes ==============

@router.get("/valves", response_model=List[ValveResponse])
async def list_valves(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all valves."""
    valves = db.query(Valve).all()
    return valves


@router.post("/valves", response_model=ValveResponse)
async def create_valve(
    valve: ValveCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Register a new valve."""
    device = db.query(Device).filter(Device.id == valve.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    if device.device_type != DeviceType.VALVE_NODE:
        raise HTTPException(status_code=400, detail="Device is not a valve node")

    db_valve = Valve(
        device_id=valve.device_id,
        channel=valve.channel,
        name=valve.name or f"Valve {valve.channel}",
    )
    db.add(db_valve)
    db.commit()
    db.refresh(db_valve)
    return db_valve


@router.post("/valves/{valve_id}/open", response_model=CommandResponse)
async def open_valve(
    valve_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Open a valve."""
    valve = db.query(Valve).filter(Valve.id == valve_id).first()
    if not valve:
        raise HTTPException(status_code=404, detail="Valve not found")

    device = valve.device
    response = await mesh_client.valve_open(device.node_id, valve.channel)

    if response and response.ack:
        valve.state = ValveState.OPEN
        valve.last_changed = datetime.utcnow()
        db.commit()
        log_event(db, device.id, "valve_opened", f"Valve {valve.name} opened")
        return CommandResponse(success=True, message="Valve opened")
    else:
        error = response.error if response else "No response from device"
        return CommandResponse(success=False, message=f"Failed: {error}")


@router.post("/valves/{valve_id}/close", response_model=CommandResponse)
async def close_valve(
    valve_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Close a valve."""
    valve = db.query(Valve).filter(Valve.id == valve_id).first()
    if not valve:
        raise HTTPException(status_code=404, detail="Valve not found")

    device = valve.device
    response = await mesh_client.valve_close(device.node_id, valve.channel)

    if response and response.ack:
        valve.state = ValveState.CLOSED
        valve.last_changed = datetime.utcnow()
        db.commit()
        log_event(db, device.id, "valve_closed", f"Valve {valve.name} closed")
        return CommandResponse(success=True, message="Valve closed")
    else:
        error = response.error if response else "No response from device"
        return CommandResponse(success=False, message=f"Failed: {error}")


@router.get("/valves/{valve_id}/status", response_model=ValveResponse)
async def get_valve_status(
    valve_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get valve status."""
    valve = db.query(Valve).filter(Valve.id == valve_id).first()
    if not valve:
        raise HTTPException(status_code=404, detail="Valve not found")

    # Try to get fresh status from device
    device = valve.device
    response = await mesh_client.valve_status(device.node_id, valve.channel)

    if response and response.ack and response.valve_state:
        valve.state = ValveState(response.valve_state)
        db.commit()

    return valve


# ============== VFD Routes ==============

@router.get("/vfds", response_model=List[VFDResponse])
async def list_vfds(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all VFDs."""
    vfds = db.query(VFD).all()
    return vfds


@router.post("/vfds", response_model=VFDResponse)
async def create_vfd(
    vfd: VFDCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Register a new VFD."""
    device = db.query(Device).filter(Device.id == vfd.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    if device.device_type != DeviceType.VFD_NODE:
        raise HTTPException(status_code=400, detail="Device is not a VFD node")

    db_vfd = VFD(
        device_id=vfd.device_id,
        name=vfd.name or "Solar Pump VFD",
    )
    db.add(db_vfd)
    db.commit()
    db.refresh(db_vfd)
    return db_vfd


@router.post("/vfds/{vfd_id}/start", response_model=CommandResponse)
async def start_vfd(
    vfd_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Start the VFD."""
    vfd = db.query(VFD).filter(VFD.id == vfd_id).first()
    if not vfd:
        raise HTTPException(status_code=404, detail="VFD not found")

    device = vfd.device
    response = await mesh_client.vfd_start(device.node_id)

    if response and response.ack:
        vfd.running = True
        vfd.last_updated = datetime.utcnow()
        db.commit()
        log_event(db, device.id, "vfd_started", f"VFD {vfd.name} started")
        return CommandResponse(success=True, message="VFD started")
    else:
        error = response.error if response else "No response from device"
        return CommandResponse(success=False, message=f"Failed: {error}")


@router.post("/vfds/{vfd_id}/stop", response_model=CommandResponse)
async def stop_vfd(
    vfd_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Stop the VFD."""
    vfd = db.query(VFD).filter(VFD.id == vfd_id).first()
    if not vfd:
        raise HTTPException(status_code=404, detail="VFD not found")

    device = vfd.device
    response = await mesh_client.vfd_stop(device.node_id)

    if response and response.ack:
        vfd.running = False
        vfd.last_updated = datetime.utcnow()
        db.commit()
        log_event(db, device.id, "vfd_stopped", f"VFD {vfd.name} stopped")
        return CommandResponse(success=True, message="VFD stopped")
    else:
        error = response.error if response else "No response from device"
        return CommandResponse(success=False, message=f"Failed: {error}")


@router.post("/vfds/{vfd_id}/frequency", response_model=CommandResponse)
async def set_vfd_frequency(
    vfd_id: int,
    freq: VFDFrequencySet,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Set VFD frequency."""
    vfd = db.query(VFD).filter(VFD.id == vfd_id).first()
    if not vfd:
        raise HTTPException(status_code=404, detail="VFD not found")

    device = vfd.device
    response = await mesh_client.vfd_set_frequency(device.node_id, freq.frequency)

    if response and response.ack:
        vfd.frequency = freq.frequency
        vfd.last_updated = datetime.utcnow()
        db.commit()
        log_event(db, device.id, "vfd_freq_set", f"VFD frequency set to {freq.frequency} Hz")
        return CommandResponse(success=True, message=f"Frequency set to {freq.frequency} Hz")
    else:
        error = response.error if response else "No response from device"
        return CommandResponse(success=False, message=f"Failed: {error}")


@router.get("/vfds/{vfd_id}/status", response_model=VFDResponse)
async def get_vfd_status(
    vfd_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get VFD status."""
    vfd = db.query(VFD).filter(VFD.id == vfd_id).first()
    if not vfd:
        raise HTTPException(status_code=404, detail="VFD not found")

    # Try to get fresh status from device
    device = vfd.device
    response = await mesh_client.vfd_status(device.node_id)

    if response and response.ack:
        if response.vfd_running is not None:
            vfd.running = response.vfd_running
        if response.vfd_frequency is not None:
            vfd.frequency = response.vfd_frequency
        if response.vfd_current is not None:
            vfd.output_current = response.vfd_current
        if response.vfd_dc_voltage is not None:
            vfd.dc_voltage = response.vfd_dc_voltage
        if response.vfd_output_voltage is not None:
            vfd.output_voltage = response.vfd_output_voltage
        if response.vfd_fault is not None:
            vfd.fault_code = response.vfd_fault
        vfd.last_updated = datetime.utcnow()
        db.commit()

    return vfd


# ============== Schedule Routes ==============

@router.get("/schedules", response_model=List[ScheduleResponse])
async def list_schedules(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """List all schedules."""
    schedules = db.query(Schedule).all()
    return schedules


@router.post("/schedules", response_model=ScheduleResponse)
async def create_schedule(
    schedule: ScheduleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new schedule."""
    device = db.query(Device).filter(Device.id == schedule.device_id).first()
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    db_schedule = Schedule(
        device_id=schedule.device_id,
        name=schedule.name,
        action=schedule.action,
        action_params=schedule.action_params,
        cron_expression=schedule.cron_expression,
        enabled=schedule.enabled,
    )
    db.add(db_schedule)
    db.commit()
    db.refresh(db_schedule)

    # Register with scheduler
    from app.scheduler import register_schedule
    register_schedule(db_schedule)

    return db_schedule


@router.put("/schedules/{schedule_id}", response_model=ScheduleResponse)
async def update_schedule(
    schedule_id: int,
    schedule_update: ScheduleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Update a schedule."""
    schedule = db.query(Schedule).filter(Schedule.id == schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    update_data = schedule_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(schedule, key, value)

    db.commit()
    db.refresh(schedule)

    # Update scheduler
    from app.scheduler import update_schedule_job
    update_schedule_job(schedule)

    return schedule


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Delete a schedule."""
    schedule = db.query(Schedule).filter(Schedule.id == schedule_id).first()
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")

    # Remove from scheduler
    from app.scheduler import remove_schedule
    remove_schedule(schedule_id)

    db.delete(schedule)
    db.commit()
    return {"message": "Schedule deleted"}


# ============== Log Routes ==============

@router.get("/logs", response_model=EventLogList)
async def get_logs(
    page: int = 1,
    per_page: int = 50,
    device_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Get event logs with pagination."""
    query = db.query(EventLog)

    if device_id:
        query = query.filter(EventLog.device_id == device_id)

    total = query.count()
    events = (
        query
        .order_by(EventLog.timestamp.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    return EventLogList(
        events=events,
        total=total,
        page=page,
        per_page=per_page,
    )


# ============== Mesh Status Routes ==============

@router.get("/mesh/status")
async def get_mesh_status(current_user: User = Depends(get_current_user)):
    """Get Meshtastic mesh status."""
    return {
        "connected": mesh_client.connected,
        "nodes": mesh_client.nodes,
    }


# ============== Helper Functions ==============

def log_event(db: Session, device_id: Optional[int], event_type: str, details: str):
    """Log an event to the database."""
    event = EventLog(
        device_id=device_id,
        event_type=event_type,
        details=details,
    )
    db.add(event)
    db.commit()
