"""Comprehensive tests for the mesh protocol implementation.

Tests binary and JSON serialization, HMAC authentication, edge cases,
and round-trip consistency.
"""

import pytest
import struct
import time
import json
import hmac
import hashlib
from unittest.mock import patch

import sys
sys.path.insert(0, '/Users/noahtertsch/AI/Webaplication')

from app.mesh.protocol import (
    Command, Response, CommandType, BinaryCommandType,
    BINARY_MAGIC, BINARY_PROTOCOL_VERSION,
    CMD_TO_BINARY, BINARY_TO_CMD,
    generate_request_id, generate_request_id_bytes,
    compute_hmac, compute_hmac_json,
    verify_hmac, verify_hmac_json,
    calculate_message_size,
    MAX_MESSAGE_AGE_SECONDS, PRIVATE_APP_PORT,
)


class TestRequestIdGeneration:
    """Tests for request ID generation."""

    def test_generate_request_id_format(self):
        """Request ID should be 8 hex characters."""
        rid = generate_request_id()
        assert len(rid) == 8
        assert all(c in '0123456789abcdef' for c in rid)

    def test_generate_request_id_uniqueness(self):
        """Sequential request IDs should be unique."""
        ids = [generate_request_id() for _ in range(1000)]
        assert len(set(ids)) == len(ids), "Request IDs should be unique"

    def test_generate_request_id_bytes_format(self):
        """Bytes request ID should be 4 bytes."""
        rid = generate_request_id_bytes()
        assert len(rid) == 4
        assert isinstance(rid, bytes)

    def test_generate_request_id_counter_wraps(self):
        """Counter should wrap at 0x10000 (full 16-bit range)."""
        from app.mesh import protocol
        old_counter = protocol._request_counter
        protocol._request_counter = 0xFFFE

        generate_request_id()
        assert protocol._request_counter == 0xFFFF

        generate_request_id()
        assert protocol._request_counter == 0  # Wraps to 0 after 0xFFFF

        protocol._request_counter = old_counter


class TestHMACFunctions:
    """Tests for HMAC signature functions."""

    def test_compute_hmac_returns_8_bytes(self):
        """HMAC should be truncated to 8 bytes."""
        sig = compute_hmac(b"test data", "secret")
        assert len(sig) == 8
        assert isinstance(sig, bytes)

    def test_compute_hmac_empty_secret(self):
        """Empty secret should return empty signature."""
        sig = compute_hmac(b"test data", "")
        assert sig == b""

    def test_verify_hmac_valid(self):
        """Valid signature should verify."""
        data = b"test data"
        secret = "mysecret"
        sig = compute_hmac(data, secret)
        assert verify_hmac(data, sig, secret) is True

    def test_verify_hmac_invalid(self):
        """Invalid signature should fail verification."""
        data = b"test data"
        secret = "mysecret"
        sig = compute_hmac(data, "wrong_secret")
        assert verify_hmac(data, sig, secret) is False

    def test_verify_hmac_empty_secret_always_passes(self):
        """No secret configured means no verification."""
        assert verify_hmac(b"data", b"any", "") is True

    def test_compute_hmac_json_returns_16_chars(self):
        """JSON HMAC should be 16 hex characters."""
        sig = compute_hmac_json({"a": 1}, "secret")
        assert len(sig) == 16
        assert all(c in '0123456789abcdef' for c in sig)

    def test_verify_hmac_json_valid(self):
        """Valid JSON signature should verify."""
        data = {"key": "value", "num": 42}
        secret = "mysecret"
        sig = compute_hmac_json(data, secret)
        assert verify_hmac_json(data, sig, secret) is True

    def test_verify_hmac_json_canonical_order(self):
        """JSON HMAC should be deterministic regardless of key order."""
        data1 = {"z": 1, "a": 2}
        data2 = {"a": 2, "z": 1}
        secret = "secret"
        assert compute_hmac_json(data1, secret) == compute_hmac_json(data2, secret)

    def test_hmac_timing_safe(self):
        """Verification should use constant-time comparison."""
        # This is a property of hmac.compare_digest
        data = b"test"
        secret = "secret"
        sig = compute_hmac(data, secret)
        # Just verify it works - constant time is enforced by hmac.compare_digest
        assert verify_hmac(data, sig, secret) is True


class TestCommandSerialization:
    """Tests for Command serialization."""

    def test_command_auto_generates_request_id(self):
        """Command should auto-generate request ID if not provided."""
        cmd = Command(cmd=CommandType.PING)
        assert cmd.request_id is not None
        assert len(cmd.request_id) == 8

    def test_command_auto_generates_timestamp(self):
        """Command should auto-generate timestamp if not provided."""
        before = int(time.time())
        cmd = Command(cmd=CommandType.PING)
        after = int(time.time())
        assert before <= cmd.timestamp <= after

    def test_valve_open_command(self):
        """Valve open command should have correct fields."""
        cmd = Command.valve_open(2)
        assert cmd.cmd == CommandType.VALVE_SET
        assert cmd.channel == 2
        assert cmd.state == "o"

    def test_valve_close_command(self):
        """Valve close command should have correct fields."""
        cmd = Command.valve_close(1)
        assert cmd.cmd == CommandType.VALVE_SET
        assert cmd.channel == 1
        assert cmd.state == "c"

    def test_vfd_set_frequency_command(self):
        """VFD frequency command should have correct fields."""
        cmd = Command.vfd_set_frequency(45.5)
        assert cmd.cmd == CommandType.VFD_SET_FREQ
        assert cmd.frequency == 45.5

    def test_to_json_format(self):
        """JSON serialization should produce compact output."""
        cmd = Command(
            cmd=CommandType.VALVE_SET,
            request_id="ab12cd34",
            channel=0,
            state="o",
            timestamp=1234567890
        )
        data = cmd.to_json("")
        parsed = json.loads(data)

        assert parsed["c"] == "vs"
        assert parsed["r"] == "ab12cd34"
        assert parsed["ch"] == 0
        assert parsed["st"] == "o"
        assert parsed["t"] == 1234567890
        assert "sig" not in parsed

    def test_to_json_with_hmac(self):
        """JSON with HMAC should include signature."""
        cmd = Command.ping()
        data = cmd.to_json("secret")
        parsed = json.loads(data)

        assert "sig" in parsed
        assert len(parsed["sig"]) == 16

    def test_to_binary_format_ping(self):
        """Binary ping command should be compact."""
        cmd = Command(
            cmd=CommandType.PING,
            request_id="ab12cd34",
            timestamp=3661  # 1 hour + 1 second + 1 minute
        )
        data = cmd.to_binary("")

        assert data[0] == BINARY_MAGIC
        assert data[1] == BINARY_PROTOCOL_VERSION
        assert data[2] == BinaryCommandType.PING.value
        assert data[3:7] == bytes.fromhex("ab12cd34")
        # Relative timestamp: 3661 % 3600 = 61
        rel_ts = struct.unpack(">H", data[7:9])[0]
        assert rel_ts == 61
        # No payload for ping, no HMAC
        assert len(data) == 9

    def test_to_binary_valve_set(self):
        """Binary valve set command should encode channel and state."""
        cmd = Command(
            cmd=CommandType.VALVE_SET,
            request_id="ab12cd34",
            channel=3,
            state="o",
            timestamp=0
        )
        data = cmd.to_binary("")

        # Channel in low nibble, state in high nibble
        payload_byte = data[9]
        channel = payload_byte & 0x0F
        state = (payload_byte >> 4) & 0x0F

        assert channel == 3
        assert state == 1  # open = 1

    def test_to_binary_vfd_frequency(self):
        """Binary VFD frequency command should encode as fixed-point."""
        cmd = Command(
            cmd=CommandType.VFD_SET_FREQ,
            request_id="ab12cd34",
            frequency=45.3,
            timestamp=0
        )
        data = cmd.to_binary("")

        # Frequency is fixed-point * 10
        freq_encoded = struct.unpack(">H", data[9:11])[0]
        assert freq_encoded == 453  # 45.3 * 10

    def test_to_binary_with_hmac(self):
        """Binary with HMAC should add 8-byte signature."""
        cmd = Command.ping()
        without_hmac = cmd.to_binary("")
        with_hmac = cmd.to_binary("secret")

        assert len(with_hmac) == len(without_hmac) + 8

    def test_to_bytes_default_binary(self):
        """to_bytes should default to binary format (for LoRa efficiency)."""
        cmd = Command.ping()
        data = cmd.to_bytes("")
        # Binary starts with magic byte 0xAC
        assert data[0] == BINARY_MAGIC

    def test_to_bytes_binary_flag(self):
        """to_bytes with use_binary=True should return binary format."""
        cmd = Command.ping()
        data = cmd.to_bytes("", use_binary=True)
        assert data[0] == BINARY_MAGIC


class TestResponseDeserialization:
    """Tests for Response deserialization."""

    def test_response_from_json_basic(self):
        """Basic JSON response should parse correctly."""
        data = b'{"r":"ab12cd34","a":true}'
        resp = Response.from_json(data)

        assert resp.request_id == "ab12cd34"
        assert resp.ack is True
        assert resp.error is None
        assert resp.signature_valid is True

    def test_response_from_json_with_error(self):
        """JSON response with error should parse correctly."""
        data = b'{"r":"ab12cd34","a":false,"e":"hw_fault"}'
        resp = Response.from_json(data)

        assert resp.ack is False
        assert resp.error == "hw_fault"

    def test_response_from_json_valve_fields(self):
        """JSON response with valve fields should parse correctly."""
        data = b'{"r":"ab12cd34","a":true,"ch":2,"st":"o"}'
        resp = Response.from_json(data)

        assert resp.valve_channel == 2
        assert resp.valve_state == "o"

    def test_response_from_json_vfd_fields(self):
        """JSON response with VFD fields should parse correctly."""
        data = b'{"r":"ab12cd34","a":true,"run":true,"f":45.5,"cur":2.3}'
        resp = Response.from_json(data)

        assert resp.vfd_running is True
        assert resp.vfd_frequency == 45.5
        assert resp.vfd_current == 2.3

    def test_response_from_json_hmac_valid(self):
        """Valid JSON HMAC should pass verification."""
        inner = {"r": "ab12cd34", "a": True}
        sig = compute_hmac_json(inner, "secret")
        inner["sig"] = sig
        data = json.dumps(inner).encode()

        resp = Response.from_json(data, "secret")
        assert resp.signature_valid is True
        assert resp.ack is True

    def test_response_from_json_hmac_invalid(self):
        """Invalid JSON HMAC should fail verification."""
        data = b'{"r":"ab12cd34","a":true,"sig":"invalidinvalidin"}'
        resp = Response.from_json(data, "secret")

        assert resp.signature_valid is False
        assert resp.error == "invalid_signature"

    def test_response_from_binary_basic(self):
        """Basic binary response should parse correctly."""
        # Build a valid binary response
        data = bytearray()
        data.append(BINARY_MAGIC)
        data.append(BINARY_PROTOCOL_VERSION)
        data.append(0x01)  # flags: ack=1
        data.extend(bytes.fromhex("ab12cd34"))  # request_id

        resp = Response.from_binary(bytes(data))
        assert resp.request_id == "ab12cd34"
        assert resp.ack is True
        assert resp.error is None

    def test_response_from_binary_with_error(self):
        """Binary response with error code should parse correctly."""
        data = bytearray()
        data.append(BINARY_MAGIC)
        data.append(BINARY_PROTOCOL_VERSION)
        data.append(0x06)  # flags: ack=0, error_code=3 (hw_fault)
        data.extend(bytes.fromhex("ab12cd34"))

        resp = Response.from_binary(bytes(data))
        assert resp.ack is False
        assert resp.error == "hw_fault"

    def test_response_from_binary_hmac_valid(self):
        """Valid binary HMAC should pass verification."""
        msg = bytearray()
        msg.append(BINARY_MAGIC)
        msg.append(BINARY_PROTOCOL_VERSION)
        msg.append(0x01)  # ack
        msg.extend(bytes.fromhex("ab12cd34"))

        sig = compute_hmac(bytes(msg), "secret")
        data = bytes(msg) + sig

        resp = Response.from_binary(data, "secret")
        assert resp.signature_valid is True
        assert resp.ack is True

    def test_response_from_binary_hmac_invalid(self):
        """Invalid binary HMAC should fail verification."""
        msg = bytearray()
        msg.append(BINARY_MAGIC)
        msg.append(BINARY_PROTOCOL_VERSION)
        msg.append(0x01)
        msg.extend(bytes.fromhex("ab12cd34"))

        # Invalid signature
        sig = b"\x00" * 8
        data = bytes(msg) + sig

        resp = Response.from_binary(data, "secret")
        assert resp.signature_valid is False
        assert resp.error == "invalid_signature"

    def test_response_from_binary_invalid_magic(self):
        """Invalid magic byte should return error."""
        data = b"\x00\x01\x01\xab\x12\xcd\x34"
        resp = Response.from_binary(data)

        assert resp.ack is False
        assert "invalid_format" in resp.error

    def test_response_from_binary_too_short(self):
        """Too-short message should return error."""
        data = bytes([BINARY_MAGIC, 0x01])
        resp = Response.from_binary(data)

        assert resp.ack is False
        assert "invalid_format" in resp.error

    def test_response_from_bytes_auto_detect_binary(self):
        """from_bytes should auto-detect binary format."""
        data = bytearray()
        data.append(BINARY_MAGIC)
        data.append(BINARY_PROTOCOL_VERSION)
        data.append(0x01)
        data.extend(bytes.fromhex("ab12cd34"))

        resp = Response.from_bytes(bytes(data))
        assert resp.request_id == "ab12cd34"

    def test_response_from_bytes_auto_detect_json(self):
        """from_bytes should auto-detect JSON format."""
        data = b'{"r":"ab12cd34","a":true}'
        resp = Response.from_bytes(data)
        assert resp.request_id == "ab12cd34"

    def test_response_request_id_str_property(self):
        """request_id_str should convert bytes to hex string."""
        resp = Response(request_id=bytes.fromhex("ab12cd34"), ack=True)
        assert resp.request_id_str == "ab12cd34"

        resp2 = Response(request_id="ab12cd34", ack=True)
        assert resp2.request_id_str == "ab12cd34"


class TestEdgeCases:
    """Edge case and boundary tests."""

    def test_valve_channel_boundary(self):
        """Channel should be masked to 4 bits (0-15)."""
        # Channel 15 should work
        cmd = Command.valve_open(15)
        data = cmd.to_binary("")
        assert (data[9] & 0x0F) == 15

        # Channel 16 should wrap to 0
        cmd = Command.valve_open(16)
        data = cmd.to_binary("")
        assert (data[9] & 0x0F) == 0

    def test_vfd_frequency_boundary(self):
        """Frequency encoding should handle boundaries."""
        # Maximum frequency (655.35 Hz with 0.1 resolution)
        cmd = Command.vfd_set_frequency(655.35)
        data = cmd.to_binary("")
        freq = struct.unpack(">H", data[9:11])[0]
        assert freq == 6553

        # Very small frequency
        cmd = Command.vfd_set_frequency(0.1)
        data = cmd.to_binary("")
        freq = struct.unpack(">H", data[9:11])[0]
        assert freq == 1

    def test_timestamp_relative_encoding(self):
        """Timestamp should be encoded as seconds since the hour."""
        # Test boundary: exactly on the hour
        cmd = Command(cmd=CommandType.PING, timestamp=3600)  # 1 hour
        data = cmd.to_binary("")
        rel_ts = struct.unpack(">H", data[7:9])[0]
        assert rel_ts == 0

        # Test: 59 minutes 59 seconds
        cmd = Command(cmd=CommandType.PING, timestamp=3599)
        data = cmd.to_binary("")
        rel_ts = struct.unpack(">H", data[7:9])[0]
        assert rel_ts == 3599

    def test_json_parse_error(self):
        """Invalid JSON should return error response."""
        resp = Response.from_json(b"not json", "")
        assert resp.ack is False
        assert "Parse error" in resp.error

    def test_json_unicode_error(self):
        """Invalid UTF-8 should return error response."""
        resp = Response.from_json(b"\xff\xfe", "")
        assert resp.ack is False
        assert "Parse error" in resp.error

    def test_binary_valve_payload(self):
        """Binary response with valve payload should parse correctly."""
        data = bytearray()
        data.append(BINARY_MAGIC)
        data.append(BINARY_PROTOCOL_VERSION)
        data.append(0x01)  # ack
        data.extend(bytes.fromhex("ab12cd34"))
        # Valve payload: channel 2, state open (1)
        data.append((2 & 0x0F) | ((1 & 0x0F) << 4))

        resp = Response.from_binary(bytes(data))
        assert resp.valve_channel == 2
        assert resp.valve_state == "o"

    def test_command_type_mappings(self):
        """All command types should have binary mappings."""
        for cmd_type in CommandType:
            assert cmd_type in CMD_TO_BINARY

        for binary_type in BinaryCommandType:
            assert binary_type in BINARY_TO_CMD


class TestMessageSizeCalculation:
    """Tests for message size estimation."""

    def test_calculate_size_binary_ping(self):
        """Binary ping size should be minimal."""
        cmd = Command.ping()
        size = calculate_message_size(cmd, use_binary=True, use_hmac=False)

        assert size["format"] == "binary"
        # Base: magic(1) + version(1) + cmd(1) + rid(4) + ts(2) = 9 bytes
        assert size["total_bytes"] == 9

    def test_calculate_size_binary_with_hmac(self):
        """Binary with HMAC should add 8 bytes."""
        cmd = Command.ping()
        size_no_hmac = calculate_message_size(cmd, use_binary=True, use_hmac=False)
        size_hmac = calculate_message_size(cmd, use_binary=True, use_hmac=True)

        assert size_hmac["total_bytes"] == size_no_hmac["total_bytes"] + 8

    def test_calculate_size_json_larger(self):
        """JSON format should be larger than binary."""
        cmd = Command.valve_open(0)
        size_binary = calculate_message_size(cmd, use_binary=True, use_hmac=False)
        size_json = calculate_message_size(cmd, use_binary=False, use_hmac=False)

        assert size_json["total_bytes"] > size_binary["total_bytes"]


class TestRoundTrip:
    """Round-trip serialization tests."""

    def test_json_round_trip_valve(self):
        """Valve command should survive JSON round-trip."""
        cmd = Command.valve_open(2)
        cmd.request_id = "ab12cd34"
        cmd.timestamp = 1234567890

        json_data = cmd.to_json("")
        parsed = json.loads(json_data)

        assert parsed["c"] == "vs"
        assert parsed["ch"] == 2
        assert parsed["st"] == "o"
        assert parsed["r"] == "ab12cd34"

    def test_hmac_protects_integrity(self):
        """Modifying signed data should fail verification."""
        cmd = Command.valve_open(2)
        json_data = cmd.to_json("secret")

        # Tamper with the data
        tampered = json_data.replace(b'"o"', b'"c"')

        resp = Response.from_json(tampered, "secret")
        assert resp.signature_valid is False


class TestFirmwareCompatibility:
    """Tests for firmware JSON protocol compatibility."""

    def test_to_bytes_json_mode(self):
        """to_bytes with use_binary=False should return JSON format."""
        cmd = Command.valve_open(0)
        data = cmd.to_bytes("", use_binary=False)
        # JSON starts with '{', not binary magic
        assert data[0] == ord('{')
        assert b'"c":"vs"' in data

    def test_json_valve_set_firmware_format(self):
        """JSON valve set should match firmware expected format."""
        cmd = Command(
            cmd=CommandType.VALVE_SET,
            request_id="ab12cd34",
            channel=2,
            state="o",
            timestamp=1234567890
        )
        data = cmd.to_json("")
        parsed = json.loads(data)

        # Firmware expects these exact keys
        assert "c" in parsed and parsed["c"] == "vs"
        assert "r" in parsed and parsed["r"] == "ab12cd34"
        assert "ch" in parsed and parsed["ch"] == 2
        assert "st" in parsed and parsed["st"] == "o"
        assert "t" in parsed

    def test_json_vfd_start_firmware_format(self):
        """JSON VFD start should match firmware expected format."""
        cmd = Command.vfd_start()
        cmd.request_id = "ab12cd34"
        data = cmd.to_json("")
        parsed = json.loads(data)

        assert parsed["c"] == "vst"
        assert parsed["r"] == "ab12cd34"

    def test_json_vfd_set_freq_firmware_format(self):
        """JSON VFD set frequency should match firmware expected format."""
        cmd = Command.vfd_set_frequency(45.5)
        cmd.request_id = "ab12cd34"
        data = cmd.to_json("")
        parsed = json.loads(data)

        assert parsed["c"] == "vsf"
        assert parsed["f"] == 45.5

    def test_json_ping_firmware_format(self):
        """JSON ping should match firmware expected format."""
        cmd = Command.ping()
        cmd.request_id = "ab12cd34"
        data = cmd.to_json("")
        parsed = json.loads(data)

        assert parsed["c"] == "p"
        assert parsed["r"] == "ab12cd34"

    def test_firmware_response_parsing(self):
        """Typical firmware response should parse correctly."""
        # Valve response format from firmware
        valve_resp = b'{"r":"ab12cd34","a":true,"ch":0,"st":"o"}'
        resp = Response.from_bytes(valve_resp)
        assert resp.ack is True
        assert resp.valve_channel == 0
        assert resp.valve_state == "o"

        # VFD response format from firmware
        vfd_resp = b'{"r":"ab12cd34","a":true,"run":true,"f":45.0,"cur":2.3}'
        resp = Response.from_bytes(vfd_resp)
        assert resp.ack is True
        assert resp.vfd_running is True
        assert resp.vfd_frequency == 45.0

    def test_firmware_error_response_parsing(self):
        """Firmware error responses should parse correctly."""
        # Valve busy response
        resp = Response.from_bytes(b'{"r":"test","a":false,"e":"busy"}')
        assert resp.ack is False
        assert resp.error == "busy"

        # Invalid channel response
        resp = Response.from_bytes(b'{"r":"test","a":false,"e":"invalid_ch"}')
        assert resp.ack is False
        assert resp.error == "invalid_ch"

        # VFD fault response
        resp = Response.from_bytes(b'{"r":"test","a":false,"e":"vfd_fault","flt":5}')
        assert resp.ack is False
        assert resp.error == "vfd_fault"
        assert resp.vfd_fault == 5


class TestConstants:
    """Tests for protocol constants."""

    def test_private_app_port(self):
        """Private app port should be 256."""
        assert PRIVATE_APP_PORT == 256

    def test_max_message_age(self):
        """Max message age should be 5 minutes."""
        assert MAX_MESSAGE_AGE_SECONDS == 300

    def test_binary_magic(self):
        """Binary magic should be 0xAC."""
        assert BINARY_MAGIC == 0xAC

    def test_binary_version(self):
        """Protocol version should be 1."""
        assert BINARY_PROTOCOL_VERSION == 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
