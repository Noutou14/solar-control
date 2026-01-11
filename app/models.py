"""SQLAlchemy database models."""

from datetime import datetime
from enum import Enum as PyEnum

from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, Enum, Float
from sqlalchemy.orm import relationship

from app.database import Base


class DeviceType(str, PyEnum):
    """Device type enumeration."""
    VALVE_NODE = "valve_node"
    VFD_NODE = "vfd_node"
    GATEWAY = "gateway"


class DeviceStatus(str, PyEnum):
    """Device connection status."""
    ONLINE = "online"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


class ValveState(str, PyEnum):
    """Valve state enumeration."""
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class User(Base):
    """User account model."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    is_admin = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login = Column(DateTime, nullable=True)


class Device(Base):
    """Meshtastic device node model."""
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    node_id = Column(String(20), unique=True, index=True, nullable=False)  # Meshtastic node ID (hex)
    device_type = Column(Enum(DeviceType), nullable=False)
    status = Column(Enum(DeviceStatus), default=DeviceStatus.UNKNOWN)
    last_seen = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    valves = relationship("Valve", back_populates="device", cascade="all, delete-orphan")
    vfd = relationship("VFD", back_populates="device", uselist=False, cascade="all, delete-orphan")
    schedules = relationship("Schedule", back_populates="device", cascade="all, delete-orphan")
    events = relationship("EventLog", back_populates="device", cascade="all, delete-orphan")


class Valve(Base):
    """Latching solenoid valve model."""
    __tablename__ = "valves"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    channel = Column(Integer, nullable=False)  # 0-3 for RAK13001
    name = Column(String(100), default="")
    state = Column(Enum(ValveState), default=ValveState.UNKNOWN)
    last_changed = Column(DateTime, nullable=True)

    # Relationships
    device = relationship("Device", back_populates="valves")


class VFD(Base):
    """Veichi VFD (Variable Frequency Drive) model."""
    __tablename__ = "vfds"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    name = Column(String(100), default="")
    running = Column(Boolean, default=False)
    frequency = Column(Float, default=0.0)  # Hz
    output_current = Column(Float, default=0.0)  # Amps
    dc_voltage = Column(Float, default=0.0)  # Volts
    output_voltage = Column(Float, default=0.0)  # Volts
    fault_code = Column(Integer, default=0)
    last_updated = Column(DateTime, nullable=True)

    # Relationships
    device = relationship("Device", back_populates="vfd")


class Schedule(Base):
    """Scheduled action model."""
    __tablename__ = "schedules"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    name = Column(String(100), nullable=False)
    action = Column(String(50), nullable=False)  # e.g., "valve_open", "vfd_start", "vfd_set_freq"
    action_params = Column(String(255), nullable=True)  # JSON string for parameters
    cron_expression = Column(String(100), nullable=False)  # Cron format
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_run = Column(DateTime, nullable=True)

    # Relationships
    device = relationship("Device", back_populates="schedules")


class EventLog(Base):
    """Event logging model."""
    __tablename__ = "event_logs"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=True)
    event_type = Column(String(50), nullable=False)  # e.g., "valve_opened", "vfd_fault", "connection_lost"
    details = Column(String(500), nullable=True)
    timestamp = Column(DateTime, default=datetime.utcnow, index=True)

    # Relationships
    device = relationship("Device", back_populates="events")
