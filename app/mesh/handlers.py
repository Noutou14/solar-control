"""Optimized message handlers for Meshtastic responses.

Includes periodic cleanup, callback timeout protection, replay protection,
and statistics for monitoring mesh network health.
"""

import asyncio
import logging
import time
from collections import deque
from datetime import datetime
from typing import Callable, Dict, Optional, Awaitable, List, Set

from app.mesh.protocol import Response, MAX_MESSAGE_AGE_SECONDS

logger = logging.getLogger(__name__)

# Configuration
MAX_PENDING_REQUESTS = 100
TIMED_OUT_RETENTION_SECONDS = 300
CLEANUP_INTERVAL_SECONDS = 60
CALLBACK_TIMEOUT_SECONDS = 5.0
MAX_SEEN_REQUEST_IDS = 1000  # Track recent request IDs for replay detection


class ResponseHandler:
    """Handles responses from remote Meshtastic nodes with improved memory management."""

    def __init__(self):
        self._pending: Dict[str, asyncio.Future] = {}
        self._timed_out: Dict[str, float] = {}
        self._callbacks: List[Callable[[str, Response], Awaitable[None]]] = []
        self._cleanup_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

        # Replay protection: track recently seen response IDs
        self._seen_request_ids: deque = deque(maxlen=MAX_SEEN_REQUEST_IDS)
        self._seen_set: Set[str] = set()  # For O(1) lookup

        self._stats = {
            "requests_sent": 0,
            "responses_received": 0,
            "timeouts": 0,
            "late_responses": 0,
            "signature_failures": 0,
            "callback_errors": 0,
            "replay_attempts": 0,
        }

    async def start(self):
        """Start the periodic cleanup task."""
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._periodic_cleanup())
            logger.debug("Response handler cleanup task started")

    async def stop(self):
        """Stop the cleanup task and clear pending requests."""
        if self._cleanup_task and not self._cleanup_task.done():
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass

        # Cancel all pending futures
        async with self._lock:
            for future in self._pending.values():
                if not future.done():
                    future.cancel()
            self._pending.clear()
            self._timed_out.clear()
            self._seen_request_ids.clear()
            self._seen_set.clear()

        logger.debug("Response handler stopped")

    async def _periodic_cleanup(self):
        """Periodically clean up stale entries."""
        while True:
            try:
                await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
                await self._cleanup_stale_entries()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Cleanup error: {e}")

    async def _cleanup_stale_entries(self):
        """Remove stale timed-out entries."""
        async with self._lock:
            cutoff = time.time() - TIMED_OUT_RETENTION_SECONDS
            stale_keys = [rid for rid, ts in self._timed_out.items() if ts < cutoff]
            for key in stale_keys:
                del self._timed_out[key]

            if stale_keys:
                logger.debug(f"Cleaned up {len(stale_keys)} stale timed-out entries")

    def register_callback(self, callback: Callable[[str, Response], Awaitable[None]]):
        """Register a callback for all responses."""
        self._callbacks.append(callback)

    def unregister_callback(self, callback: Callable[[str, Response], Awaitable[None]]):
        """Unregister a callback."""
        if callback in self._callbacks:
            self._callbacks.remove(callback)

    async def wait_for_response(
        self,
        request_id: str,
        timeout: float = 30.0
    ) -> Optional[Response]:
        """Wait for a response with the given request ID.

        Args:
            request_id: The request ID to wait for
            timeout: Timeout in seconds

        Returns:
            Response object if received, None on timeout
        """
        # Normalize request ID to string
        if isinstance(request_id, bytes):
            request_id = request_id.hex()

        async with self._lock:
            if request_id in self._pending:
                logger.warning(f"Request {request_id} already pending")
                return None

            if len(self._pending) >= MAX_PENDING_REQUESTS:
                logger.error(f"Too many pending requests ({len(self._pending)}), rejecting new request")
                return None

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()

        future = loop.create_future()

        async with self._lock:
            self._pending[request_id] = future
            self._stats["requests_sent"] += 1

        try:
            response = await asyncio.wait_for(future, timeout=timeout)
            self._stats["responses_received"] += 1
            return response
        except asyncio.TimeoutError:
            logger.warning(f"Timeout waiting for response to {request_id}")
            self._stats["timeouts"] += 1
            async with self._lock:
                self._timed_out[request_id] = time.time()
            return None
        except asyncio.CancelledError:
            logger.debug(f"Wait for {request_id} was cancelled")
            return None
        finally:
            async with self._lock:
                self._pending.pop(request_id, None)

    def _track_seen_request_id(self, request_id: str) -> bool:
        """Track a request ID and return True if it's a replay (already seen).

        Uses a bounded deque for memory efficiency with O(1) lookup via set.
        """
        if request_id in self._seen_set:
            return True  # Replay detected

        # If deque is at max capacity, remove oldest from set
        if len(self._seen_request_ids) >= MAX_SEEN_REQUEST_IDS:
            oldest = self._seen_request_ids[0]
            self._seen_set.discard(oldest)

        # Add new request ID
        self._seen_request_ids.append(request_id)
        self._seen_set.add(request_id)
        return False

    async def handle_response(self, from_node: str, data: bytes, hmac_secret: str = ""):
        """Process an incoming response."""
        response = Response.from_bytes(data, hmac_secret)

        # Check signature validity
        if not response.signature_valid:
            logger.warning(f"Received response with invalid signature from {from_node}")
            self._stats["signature_failures"] += 1
            return

        # Normalize request ID
        request_id = response.request_id_str if hasattr(response, 'request_id_str') else str(response.request_id)

        logger.info(f"Received response from {from_node}: rid={request_id}, ack={response.ack}")

        async with self._lock:
            # Check for replay attacks (duplicate responses) - must be inside lock
            if self._track_seen_request_id(request_id):
                logger.warning(f"Replay detected: duplicate response {request_id} from {from_node}")
                self._stats["replay_attempts"] += 1
                return
            # Check if this was a timed-out request
            if request_id in self._timed_out:
                logger.info(f"Late response received for timed-out request {request_id}")
                self._stats["late_responses"] += 1
                del self._timed_out[request_id]
            elif request_id in self._pending:
                # Resolve pending future if exists
                future = self._pending[request_id]
                if not future.done():
                    future.set_result(response)

        # Call registered callbacks (with isolation and timeout)
        await self._invoke_callbacks(from_node, response)

    async def _invoke_callbacks(self, from_node: str, response: Response):
        """Invoke callbacks with error isolation and timeout protection."""
        for callback in self._callbacks:
            try:
                await asyncio.wait_for(
                    callback(from_node, response),
                    timeout=CALLBACK_TIMEOUT_SECONDS
                )
            except asyncio.TimeoutError:
                logger.error(f"Callback timeout for response from {from_node}")
                self._stats["callback_errors"] += 1
            except Exception as e:
                logger.error(f"Callback error: {e}", exc_info=True)
                self._stats["callback_errors"] += 1

    @property
    def pending_count(self) -> int:
        """Get number of pending requests."""
        return len(self._pending)

    @property
    def stats(self) -> dict:
        """Get handler statistics for monitoring."""
        return {
            **self._stats,
            "pending_requests": len(self._pending),
            "timed_out_tracking": len(self._timed_out),
        }

    def reset_stats(self):
        """Reset statistics counters."""
        self._stats = {
            "requests_sent": 0,
            "responses_received": 0,
            "timeouts": 0,
            "late_responses": 0,
            "signature_failures": 0,
            "callback_errors": 0,
            "replay_attempts": 0,
        }


# Global response handler instance
response_handler = ResponseHandler()
