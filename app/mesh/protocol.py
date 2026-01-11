"""Custom message protocol for valve/VFD control over Meshtastic."""

import json
import hmac
import hashlib
import time
import os
from enum import Enum
from dataclasses import dataclass
from typing import Optional


class CommandType(str, Enum):
    """Command types for device control."""
    # Valve commands (compact keys for LoRa efficiency)
    VALVE_SET = "vs"
    VALVE_GET = "vg"

    # VFD commands
    VFD_START = "vst"
    VFD_STOP = "vsp"
    VFD_SET_FREQ = "vsf"
    VFD_GET = "vgt"

    # System commands
    PING = "p"
    STATUS = "s"


# Request ID counter with node prefix for uniqueness
_request_counter = 0
_node_prefix = os.urandom(2).hex()  # 4 hex chars unique to this instance


def generate_request_id() -> str:
    """Generate unique request ID with counter to prevent collisions."""
    global _request_counter
    _request_counter = (_request_counter + 1) % 0xFFFF
    return f"{_node_prefix}{_request_counter:04x}"  # 8 chars total (4 prefix + 4 counter)


def compute_hmac(data: dict, secret: str) -> str:
    """Compute HMAC-SHA256 signature for message authentication."""
    if not secret:
        return ""
    # Create canonical string from data (excluding signature)
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    signature = hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()[:16]  # Truncate to 16 chars to save bandwidth
    return signature


def verify_hmac(data: dict, signature: str, secret: str) -> bool:
    """Verify HMAC signature."""
    if not secret:
        return True  # Skip verification if no secret configured
    expected = compute_hmac(data, secret)
    return hmac.compare_digest(expected, signature)


@dataclass
class Command:
    """Command message sent from Pi to remote node."""
    cmd: CommandType
    request_id: str = None
    channel: Optional[int] = None  # For valves (0-3)
    state: Optional[str] = None  # "open" or "close" for valves
    frequency: Optional[float] = None  # Hz for VFD
    timestamp: Optional[int] = None  # Unix timestamp for replay protection

    def __post_init__(self):
        if self.request_id is None:
            self.request_id = generate_request_id()
        if self.timestamp is None:
            self.timestamp = int(time.time())

    def to_bytes(self, hmac_secret: str = "") -> bytes:
        """Serialize command to bytes for transmission."""
        data = {
            "c": self.cmd.value if isinstance(self.cmd, CommandType) else self.cmd,
            "r": self.request_id,
            "t": self.timestamp,
        }
        if self.channel is not None:
            data["ch"] = self.channel
        if self.state is not None:
            data["st"] = self.state
        if self.frequency is not None:
            data["f"] = self.frequency

        # Add HMAC signature if secret is configured
        if hmac_secret:
            data["sig"] = compute_hmac(data, hmac_secret)

        return json.dumps(data, separators=(",", ":")).encode("utf-8")

    @classmethod
    def valve_open(cls, channel: int) -> "Command":
        """Create valve open command."""
        return cls(cmd=CommandType.VALVE_SET, channel=channel, state="o")

    @classmethod
    def valve_close(cls, channel: int) -> "Command":
        """Create valve close command."""
        return cls(cmd=CommandType.VALVE_SET, channel=channel, state="c")

    @classmethod
    def valve_status(cls, channel: int) -> "Command":
        """Create valve status request."""
        return cls(cmd=CommandType.VALVE_GET, channel=channel)

    @classmethod
    def vfd_start(cls) -> "Command":
        """Create VFD start command."""
        return cls(cmd=CommandType.VFD_START)

    @classmethod
    def vfd_stop(cls) -> "Command":
        """Create VFD stop command."""
        return cls(cmd=CommandType.VFD_STOP)

    @classmethod
    def vfd_set_frequency(cls, frequency: float) -> "Command":
        """Create VFD frequency set command."""
        return cls(cmd=CommandType.VFD_SET_FREQ, frequency=frequency)

    @classmethod
    def vfd_status(cls) -> "Command":
        """Create VFD status request."""
        return cls(cmd=CommandType.VFD_GET)

    @classmethod
    def ping(cls) -> "Command":
        """Create ping command."""
        return cls(cmd=CommandType.PING)


@dataclass
class Response:
    """Response message from remote node to Pi."""
    request_id: str
    ack: bool
    error: Optional[str] = None
    # Valve response fields
    valve_channel: Optional[int] = None
    valve_state: Optional[str] = None
    # VFD response fields
    vfd_running: Optional[bool] = None
    vfd_frequency: Optional[float] = None
    vfd_current: Optional[float] = None
    vfd_dc_voltage: Optional[float] = None
    vfd_output_voltage: Optional[float] = None
    vfd_fault: Optional[int] = None
    # Authentication
    signature_valid: bool = True

    @classmethod
    def from_bytes(cls, data: bytes, hmac_secret: str = "") -> "Response":
        """Deserialize response from bytes."""
        try:
            parsed = json.loads(data.decode("utf-8"))

            # Verify signature if present and secret configured
            signature_valid = True
            if hmac_secret and "sig" in parsed:
                sig = parsed.pop("sig")
                signature_valid = verify_hmac(parsed, sig, hmac_secret)
                if not signature_valid:
                    return cls(request_id="", ack=False, error="invalid_signature", signature_valid=False)

            return cls(
                request_id=parsed.get("r", parsed.get("rid", "")),
                ack=parsed.get("a", parsed.get("ack", False)),
                error=parsed.get("e", parsed.get("err")),
                valve_channel=parsed.get("ch"),
                valve_state=parsed.get("st"),
                vfd_running=parsed.get("run"),
                vfd_frequency=parsed.get("f", parsed.get("freq")),
                vfd_current=parsed.get("cur", parsed.get("curr")),
                vfd_dc_voltage=parsed.get("dcv"),
                vfd_output_voltage=parsed.get("outv"),
                vfd_fault=parsed.get("flt", parsed.get("fault")),
                signature_valid=signature_valid,
            )
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return cls(request_id="", ack=False, error=f"Parse error: {e}")


# Meshtastic port number for private app messages
PRIVATE_APP_PORT = 256  # meshtastic.portnums_pb2.PortNum.PRIVATE_APP

# Maximum message age for replay protection (5 minutes)
MAX_MESSAGE_AGE_SECONDS = 300
