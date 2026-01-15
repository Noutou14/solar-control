"""Optimized message protocol for valve/VFD control over Meshtastic LoRa.

Supports both compact binary format (preferred for LoRa efficiency) and
JSON format (for debugging/compatibility). Binary format reduces message
size by approximately 70%.
"""

import json
import hmac
import hashlib
import time
import os
import struct
from enum import Enum, IntEnum
from dataclasses import dataclass, field
from typing import Optional, Union


class CommandType(str, Enum):
    """Command types for device control (string enum for JSON compatibility)."""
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


class BinaryCommandType(IntEnum):
    """Binary command type encoding for compact wire format."""
    VALVE_SET = 0x01
    VALVE_GET = 0x02
    VFD_START = 0x10
    VFD_STOP = 0x11
    VFD_SET_FREQ = 0x12
    VFD_GET = 0x13
    PING = 0xF0
    STATUS = 0xF1


# Mapping between string and binary command types
CMD_TO_BINARY = {
    CommandType.VALVE_SET: BinaryCommandType.VALVE_SET,
    CommandType.VALVE_GET: BinaryCommandType.VALVE_GET,
    CommandType.VFD_START: BinaryCommandType.VFD_START,
    CommandType.VFD_STOP: BinaryCommandType.VFD_STOP,
    CommandType.VFD_SET_FREQ: BinaryCommandType.VFD_SET_FREQ,
    CommandType.VFD_GET: BinaryCommandType.VFD_GET,
    CommandType.PING: BinaryCommandType.PING,
    CommandType.STATUS: BinaryCommandType.STATUS,
}

BINARY_TO_CMD = {v: k for k, v in CMD_TO_BINARY.items()}


# Protocol constants
BINARY_MAGIC = 0xAC  # "AC" for Agricultural Control
BINARY_PROTOCOL_VERSION = 1


# Request ID counter with node prefix for uniqueness
_request_counter = 0
_node_prefix = os.urandom(2)  # 2 bytes unique to this instance


def generate_request_id() -> str:
    """Generate unique request ID with counter to prevent collisions."""
    global _request_counter
    _request_counter = (_request_counter + 1) % 0x10000  # Full 16-bit range (0-65535)
    return _node_prefix.hex() + f"{_request_counter:04x}"  # 8 chars total


def generate_request_id_bytes() -> bytes:
    """Generate unique 4-byte request ID for binary format."""
    global _request_counter
    _request_counter = (_request_counter + 1) % 0x10000  # Full 16-bit range (0-65535)
    return _node_prefix + struct.pack(">H", _request_counter)


def compute_hmac(data: bytes, secret: str) -> bytes:
    """Compute HMAC-SHA256 signature, returning 8 bytes (64-bit truncated)."""
    if not secret:
        return b""
    signature = hmac.new(
        secret.encode("utf-8"),
        data,
        hashlib.sha256
    ).digest()[:8]
    return signature


def compute_hmac_json(data: dict, secret: str) -> str:
    """Compute HMAC-SHA256 signature for JSON message authentication."""
    if not secret:
        return ""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    signature = hmac.new(
        secret.encode("utf-8"),
        canonical.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()[:16]  # Truncate to 16 chars to save bandwidth
    return signature


def verify_hmac(data: bytes, signature: bytes, secret: str) -> bool:
    """Verify HMAC signature using constant-time comparison."""
    if not secret:
        return True
    expected = compute_hmac(data, secret)
    return hmac.compare_digest(expected, signature)


def verify_hmac_json(data: dict, signature: str, secret: str) -> bool:
    """Verify HMAC signature for JSON data."""
    if not secret:
        return True
    expected = compute_hmac_json(data, secret)
    return hmac.compare_digest(expected, signature)


@dataclass
class Command:
    """Command message sent from Pi to remote node.

    Supports both compact binary format (preferred for LoRa) and
    JSON format (for debugging/compatibility).
    """
    cmd: CommandType
    request_id: str = None
    channel: Optional[int] = None  # For valves (0-3)
    state: Optional[str] = None  # "o" (open) or "c" (close) for valves
    frequency: Optional[float] = None  # Hz for VFD
    timestamp: Optional[int] = None  # Unix timestamp for replay protection

    def __post_init__(self):
        if self.request_id is None:
            self.request_id = generate_request_id()
        if self.timestamp is None:
            self.timestamp = int(time.time())

    def to_binary(self, hmac_secret: str = "") -> bytes:
        """Serialize to compact binary format.

        Binary format (variable length, 8-16 bytes typical):
        - Magic byte (1)
        - Version (1)
        - Command (1)
        - Request ID (4 bytes)
        - Timestamp (2 bytes, relative to hour for compactness)
        - Payload (variable, command-specific)
        - HMAC signature (8 bytes if enabled)
        """
        payload = bytearray()
        payload.append(BINARY_MAGIC)
        payload.append(BINARY_PROTOCOL_VERSION)

        # Convert command type to binary
        binary_cmd = CMD_TO_BINARY.get(self.cmd, BinaryCommandType.PING)
        payload.append(binary_cmd.value)

        # Request ID (4 bytes from hex string)
        rid_bytes = bytes.fromhex(self.request_id) if len(self.request_id) == 8 else os.urandom(4)
        payload.extend(rid_bytes[:4])

        # Relative timestamp (seconds since the hour, 2 bytes)
        rel_ts = self.timestamp % 3600 if self.timestamp else 0
        payload.extend(struct.pack(">H", rel_ts & 0xFFFF))

        # Command-specific payload
        if self.cmd == CommandType.VALVE_SET:
            # Channel (4 bits) + State (4 bits) = 1 byte
            state_val = 1 if self.state in ("o", "open") else 0
            payload.append((self.channel & 0x0F) | ((state_val & 0x0F) << 4))
        elif self.cmd == CommandType.VALVE_GET:
            payload.append(self.channel & 0x0F)
        elif self.cmd == CommandType.VFD_SET_FREQ:
            # Frequency as fixed-point: 2 bytes for 0-6553.5 Hz with 0.1 Hz resolution
            freq_int = int(self.frequency * 10) if self.frequency else 0
            payload.extend(struct.pack(">H", freq_int & 0xFFFF))

        # Add HMAC signature
        if hmac_secret:
            sig = compute_hmac(bytes(payload), hmac_secret)
            payload.extend(sig)

        return bytes(payload)

    def to_json(self, hmac_secret: str = "") -> bytes:
        """Serialize to JSON format for backward compatibility."""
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
            data["f"] = round(self.frequency, 1)

        # Add HMAC signature if secret is configured
        if hmac_secret:
            data["sig"] = compute_hmac_json(data, hmac_secret)

        return json.dumps(data, separators=(",", ":")).encode("utf-8")

    def to_bytes(self, hmac_secret: str = "", use_binary: bool = True) -> bytes:
        """Serialize command to bytes.

        Args:
            hmac_secret: Shared secret for message authentication
            use_binary: If True (default), use compact binary format (saves ~70% bandwidth)
                        Set to False for JSON format (firmware compatibility)

        Returns:
            Serialized command bytes

        Note:
            The client.py uses settings.mesh_use_binary_protocol (default: False)
            to control format. Set MESH_USE_BINARY_PROTOCOL=true when firmware
            supports binary format. Current firmware (v1) only supports JSON.
        """
        if use_binary:
            return self.to_binary(hmac_secret)
        return self.to_json(hmac_secret)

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
    request_id: Union[str, bytes]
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

    @property
    def request_id_str(self) -> str:
        """Get request ID as string."""
        if isinstance(self.request_id, bytes):
            return self.request_id.hex()
        return self.request_id

    @classmethod
    def from_binary(cls, data: bytes, hmac_secret: str = "") -> "Response":
        """Deserialize response from binary format."""
        try:
            if len(data) < 7 or data[0] != BINARY_MAGIC:
                return cls(request_id="", ack=False, error="invalid_format")

            # Verify HMAC if present
            signature_valid = True
            if hmac_secret and len(data) > 8:
                msg_data = data[:-8]
                signature = data[-8:]
                signature_valid = verify_hmac(msg_data, signature, hmac_secret)
                if not signature_valid:
                    return cls(request_id="", ack=False, error="invalid_signature", signature_valid=False)
                data = msg_data

            version = data[1]
            flags = data[2]  # Bit 0: ack, Bits 1-3: error code
            request_id = data[3:7].hex()

            ack = bool(flags & 0x01)
            error_code = (flags >> 1) & 0x07
            error = None
            if error_code:
                errors = ["", "timeout", "invalid_cmd", "hw_fault", "busy", "not_found", "auth_fail", "unknown"]
                error = errors[error_code] if error_code < len(errors) else "unknown"

            response = cls(request_id=request_id, ack=ack, error=error, signature_valid=signature_valid)

            # Parse optional payload
            if len(data) > 7:
                payload = data[7:]
                if len(payload) >= 1:
                    response.valve_channel = payload[0] & 0x0F
                    state_val = (payload[0] >> 4) & 0x0F
                    response.valve_state = "o" if state_val == 1 else "c" if state_val == 0 else "u"

            return response

        except Exception as e:
            return cls(request_id="", ack=False, error=f"parse_error: {e}")

    @classmethod
    def from_json(cls, data: bytes, hmac_secret: str = "") -> "Response":
        """Deserialize response from JSON format."""
        try:
            parsed = json.loads(data.decode("utf-8"))

            # Verify signature if present and secret configured
            signature_valid = True
            if hmac_secret and "sig" in parsed:
                sig = parsed.pop("sig")
                signature_valid = verify_hmac_json(parsed, sig, hmac_secret)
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

    @classmethod
    def from_bytes(cls, data: bytes, hmac_secret: str = "") -> "Response":
        """Auto-detect format and deserialize response."""
        if len(data) > 0 and data[0] == BINARY_MAGIC:
            return cls.from_binary(data, hmac_secret)
        return cls.from_json(data, hmac_secret)


# Meshtastic port number for private app messages
PRIVATE_APP_PORT = 256  # meshtastic.portnums_pb2.PortNum.PRIVATE_APP

# Maximum message age for replay protection (5 minutes)
MAX_MESSAGE_AGE_SECONDS = 300


def calculate_message_size(cmd: Command, use_binary: bool = True, use_hmac: bool = True) -> dict:
    """Calculate message size for airtime estimation.

    Returns dict with size breakdown for planning mesh network capacity.
    """
    if use_binary:
        # Base: Magic(1) + Version(1) + Cmd(1) + RequestID(4) + RelativeTimestamp(2) = 9 bytes
        base_size = 9
        payload_size = {
            CommandType.VALVE_SET: 1,
            CommandType.VALVE_GET: 1,
            CommandType.VFD_SET_FREQ: 2,
        }.get(cmd.cmd, 0)
        hmac_size = 8 if use_hmac else 0
        total = base_size + payload_size + hmac_size
    else:
        # JSON format - estimate
        json_data = cmd.to_json("")
        total = len(json_data) + (16 if use_hmac else 0)

    return {
        "format": "binary" if use_binary else "json",
        "total_bytes": total,
        "with_lora_overhead": total + 13,  # ~13 bytes Meshtastic header
        "estimated_airtime_ms": (total + 13) * 8 / 0.3,  # Rough estimate at SF10
    }
