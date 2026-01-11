"""Message handlers for Meshtastic responses."""

import asyncio
import logging
import time
from datetime import datetime
from typing import Callable, Dict, Optional, Awaitable, Set

from app.mesh.protocol import Response, MAX_MESSAGE_AGE_SECONDS

logger = logging.getLogger(__name__)

# Maximum number of pending requests to prevent memory exhaustion
MAX_PENDING_REQUESTS = 100


class ResponseHandler:
    """Handles responses from remote Meshtastic nodes."""

    def __init__(self):
        self._pending: Dict[str, asyncio.Future] = {}
        self._timed_out: Dict[str, float] = {}  # Track timed-out requests with timestamp
        self._callbacks: list[Callable[[str, Response], Awaitable[None]]] = []

    def register_callback(self, callback: Callable[[str, Response], Awaitable[None]]):
        """Register a callback for all responses."""
        self._callbacks.append(callback)

    async def wait_for_response(self, request_id: str, timeout: float = 30.0) -> Optional[Response]:
        """Wait for a response with the given request ID."""
        if request_id in self._pending:
            logger.warning(f"Request {request_id} already pending")
            return None

        # Check pending request limit
        if len(self._pending) >= MAX_PENDING_REQUESTS:
            logger.error(f"Too many pending requests ({len(self._pending)}), rejecting new request")
            return None

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = asyncio.get_event_loop()

        future = loop.create_future()
        self._pending[request_id] = future

        try:
            response = await asyncio.wait_for(future, timeout=timeout)
            return response
        except asyncio.TimeoutError:
            logger.warning(f"Timeout waiting for response to {request_id}")
            # Mark as timed out with timestamp for cleanup
            self._timed_out[request_id] = time.time()
            self._cleanup_timed_out()
            return None
        finally:
            self._pending.pop(request_id, None)

    def _cleanup_timed_out(self):
        """Clean up old timed-out entries to prevent memory growth."""
        if len(self._timed_out) > 100:
            # Remove entries older than 5 minutes
            cutoff = time.time() - 300
            self._timed_out = {
                rid: ts for rid, ts in self._timed_out.items()
                if ts > cutoff
            }

    async def handle_response(self, from_node: str, data: bytes, hmac_secret: str = ""):
        """Process an incoming response."""
        response = Response.from_bytes(data, hmac_secret)

        # Check signature validity
        if not response.signature_valid:
            logger.warning(f"Received response with invalid signature from {from_node}")
            return

        logger.info(f"Received response from {from_node}: rid={response.request_id}, ack={response.ack}")

        # Check if this was a timed-out request
        if response.request_id in self._timed_out:
            logger.info(f"Late response received for timed-out request {response.request_id}")
            del self._timed_out[response.request_id]
            # Still process callbacks for late responses
        elif response.request_id in self._pending:
            # Resolve pending future if exists
            future = self._pending[response.request_id]
            if not future.done():
                future.set_result(response)

        # Call registered callbacks
        for callback in self._callbacks:
            try:
                await callback(from_node, response)
            except Exception as e:
                logger.error(f"Callback error: {e}")

    @property
    def pending_count(self) -> int:
        """Get number of pending requests."""
        return len(self._pending)


# Global response handler instance
response_handler = ResponseHandler()
