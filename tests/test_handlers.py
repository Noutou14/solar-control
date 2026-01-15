"""Tests for the response handler with replay protection."""

import pytest
import asyncio
import sys
sys.path.insert(0, '/Users/noahtertsch/AI/Webaplication')

from app.mesh.handlers import ResponseHandler, MAX_SEEN_REQUEST_IDS
from app.mesh.protocol import Response


class TestResponseHandler:
    """Tests for ResponseHandler class."""

    @pytest.fixture
    def handler(self):
        """Create a fresh handler for each test."""
        return ResponseHandler()

    def test_replay_detection_first_time(self, handler):
        """First time seeing a request ID should not be flagged as replay."""
        is_replay = handler._track_seen_request_id("test123")
        assert is_replay is False

    def test_replay_detection_second_time(self, handler):
        """Second time seeing same request ID should be flagged as replay."""
        handler._track_seen_request_id("test123")
        is_replay = handler._track_seen_request_id("test123")
        assert is_replay is True

    def test_replay_detection_different_ids(self, handler):
        """Different request IDs should not be flagged as replays."""
        assert handler._track_seen_request_id("id1") is False
        assert handler._track_seen_request_id("id2") is False
        assert handler._track_seen_request_id("id3") is False

    def test_replay_detection_bounded_memory(self, handler):
        """Handler should maintain bounded memory for seen IDs."""
        # Add MAX_SEEN_REQUEST_IDS + 10 unique IDs
        for i in range(MAX_SEEN_REQUEST_IDS + 10):
            handler._track_seen_request_id(f"id{i}")

        # Deque should be at max capacity
        assert len(handler._seen_request_ids) == MAX_SEEN_REQUEST_IDS
        assert len(handler._seen_set) == MAX_SEEN_REQUEST_IDS

        # Oldest IDs should have been evicted
        assert "id0" not in handler._seen_set
        assert "id9" not in handler._seen_set

        # Recent IDs should still be tracked
        assert f"id{MAX_SEEN_REQUEST_IDS + 9}" in handler._seen_set

    def test_stats_initial_values(self, handler):
        """Stats should have correct initial values."""
        stats = handler.stats
        assert stats["requests_sent"] == 0
        assert stats["responses_received"] == 0
        assert stats["timeouts"] == 0
        assert stats["replay_attempts"] == 0

    def test_reset_stats(self, handler):
        """reset_stats should clear all counters."""
        handler._stats["requests_sent"] = 10
        handler._stats["replay_attempts"] = 5
        handler.reset_stats()

        assert handler._stats["requests_sent"] == 0
        assert handler._stats["replay_attempts"] == 0


class TestResponseHandlerAsync:
    """Async tests for ResponseHandler."""

    @pytest.fixture
    def handler(self):
        """Create a fresh handler for each test."""
        return ResponseHandler()

    @pytest.mark.asyncio
    async def test_wait_for_response_timeout(self, handler):
        """wait_for_response should return None on timeout."""
        response = await handler.wait_for_response("nonexistent", timeout=0.1)
        assert response is None
        assert handler._stats["timeouts"] == 1

    @pytest.mark.asyncio
    async def test_wait_for_response_success(self, handler):
        """wait_for_response should return response when resolved."""
        request_id = "test_success"

        async def resolve_after_delay():
            await asyncio.sleep(0.05)
            async with handler._lock:
                if request_id in handler._pending:
                    handler._pending[request_id].set_result(
                        Response(request_id=request_id, ack=True)
                    )

        asyncio.create_task(resolve_after_delay())
        response = await handler.wait_for_response(request_id, timeout=1.0)

        assert response is not None
        assert response.ack is True
        assert handler._stats["responses_received"] == 1

    @pytest.mark.asyncio
    async def test_handle_response_replay_detection(self, handler):
        """handle_response should reject duplicate responses."""
        # First response should be processed
        response_data = b'{"r":"replay_test","a":true}'
        await handler.handle_response("node1", response_data, "")
        assert handler._stats["replay_attempts"] == 0

        # Same response again should be rejected
        await handler.handle_response("node1", response_data, "")
        assert handler._stats["replay_attempts"] == 1

    @pytest.mark.asyncio
    async def test_handle_response_invalid_signature(self, handler):
        """handle_response should reject invalid signatures."""
        response_data = b'{"r":"sig_test","a":true,"sig":"invalidsignature"}'
        await handler.handle_response("node1", response_data, "secret")
        assert handler._stats["signature_failures"] == 1

    @pytest.mark.asyncio
    async def test_max_pending_requests(self, handler):
        """Handler should reject new requests when at capacity."""
        # Fill up pending requests
        for i in range(100):
            handler._pending[f"req{i}"] = asyncio.get_event_loop().create_future()

        # Next request should be rejected
        response = await handler.wait_for_response("overflow_request", timeout=0.1)
        assert response is None

    @pytest.mark.asyncio
    async def test_start_stop(self, handler):
        """start and stop should manage cleanup task correctly."""
        await handler.start()
        assert handler._cleanup_task is not None
        assert not handler._cleanup_task.done()

        await handler.stop()
        assert handler._cleanup_task.done()
        assert len(handler._pending) == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
