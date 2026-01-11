"""Pydantic schemas for API request/response validation."""

from datetime import datetime
from typing import Optional, List
from enum import Enum

from pydantic import BaseModel, Field


# Enums
class DeviceTypeEnum(str, Enum):
    VALVE_NODE = "valve_node"
    VFD_NODE = "vfd_node"
    GATEWAY = "gateway"


class DeviceStatusEnum(str, Enum):
    ONLINE = "online"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


class ValveStateEnum(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


# Auth schemas
class LoginRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    is_admin: bool


class SetupRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6)


# User schemas
class UserResponse(BaseModel):
    id: int
    username: str
    is_admin: bool
    created_at: datetime
    last_login: Optional[datetime]

    class Config:
        from_attributes = True


# Device schemas
class DeviceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    node_id: str = Field(..., min_length=1, max_length=20)
    device_type: DeviceTypeEnum


class DeviceUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)


class DeviceResponse(BaseModel):
    id: int
    name: str
    node_id: str
    device_type: DeviceTypeEnum
    status: DeviceStatusEnum
    last_seen: Optional[datetime]
    created_at: datetime

    class Config:
        from_attributes = True


# Valve schemas
class ValveCreate(BaseModel):
    device_id: int
    channel: int = Field(..., ge=0, le=3)
    name: Optional[str] = ""


class ValveResponse(BaseModel):
    id: int
    device_id: int
    channel: int
    name: str
    state: ValveStateEnum
    last_changed: Optional[datetime]

    class Config:
        from_attributes = True


class ValveAction(BaseModel):
    action: str = Field(..., pattern="^(open|close)$")


# VFD schemas
class VFDCreate(BaseModel):
    device_id: int
    name: Optional[str] = ""


class VFDResponse(BaseModel):
    id: int
    device_id: int
    name: str
    running: bool
    frequency: float
    output_current: float
    dc_voltage: float
    output_voltage: float
    fault_code: int
    last_updated: Optional[datetime]

    class Config:
        from_attributes = True


class VFDFrequencySet(BaseModel):
    frequency: float = Field(..., ge=0, le=60)


# Schedule schemas
class ScheduleCreate(BaseModel):
    device_id: int
    name: str = Field(..., min_length=1, max_length=100)
    action: str = Field(..., min_length=1, max_length=50)
    action_params: Optional[str] = None
    cron_expression: str = Field(..., min_length=1, max_length=100)
    enabled: bool = True


class ScheduleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    action: Optional[str] = Field(None, min_length=1, max_length=50)
    action_params: Optional[str] = None
    cron_expression: Optional[str] = Field(None, min_length=1, max_length=100)
    enabled: Optional[bool] = None


class ScheduleResponse(BaseModel):
    id: int
    device_id: int
    name: str
    action: str
    action_params: Optional[str]
    cron_expression: str
    enabled: bool
    created_at: datetime
    last_run: Optional[datetime]

    class Config:
        from_attributes = True


# Event log schemas
class EventLogResponse(BaseModel):
    id: int
    device_id: Optional[int]
    event_type: str
    details: Optional[str]
    timestamp: datetime

    class Config:
        from_attributes = True


class EventLogList(BaseModel):
    events: List[EventLogResponse]
    total: int
    page: int
    per_page: int


# Command response
class CommandResponse(BaseModel):
    success: bool
    message: str
    data: Optional[dict] = None
