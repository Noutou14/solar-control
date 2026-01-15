"""Meshtastic client for communicating with RAK4631 nodes.

Thread-safe implementation with robust reconnection logic and
exponential backoff for reliable mesh network communication.
"""

import asyncio
import logging
import random
import threading
from typing import Optional, Dict, Any
from datetime import datetime

from app.config import get_settings
from app.mesh.protocol import Command, Response, PRIVATE_APP_PORT
from app.mesh.handlers import response_handler

logger = logging.getLogger(__name__)
settings = get_settings()


class MeshClient:
    """Thread-safe Meshtastic mesh network client with robust reconnection."""

    # Reconnection parameters
    INITIAL_RECONNECT_DELAY = 5.0
    MAX_RECONNECT_DELAY = 300.0  # 5 minutes max
    RECONNECT_BACKOFF_FACTOR = 2.0
    RETRY_JITTER = 0.3  # 30% jitter

    # Heartbeat parameters for connection health monitoring
    HEARTBEAT_INTERVAL = 60.0  # Check connection every 60 seconds
    HEARTBEAT_TIMEOUT = 10.0   # Timeout for heartbeat response

    def __init__(self):
        self._interface = None
        self._connected = False
        self._subscribed = False
        self._nodes: Dict[str, Any] = {}
        self._reconnect_task: Optional[asyncio.Task] = None
        self._heartbeat_task: Optional[asyncio.Task] = None
        self._connection_lock = asyncio.Lock()
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None

        # Thread-safe access to shared state
        self._state_lock = threading.Lock()
        self._reconnect_attempt = 0
        self._shutting_down = False
        self._last_activity = datetime.utcnow()

    @property
    def connected(self) -> bool:
        """Thread-safe connection status check."""
        with self._state_lock:
            return self._connected

    @property
    def nodes(self) -> Dict[str, Any]:
        """Thread-safe copy of known mesh nodes."""
        with self._state_lock:
            return self._nodes.copy()

    def _set_connected(self, value: bool):
        """Thread-safe connection state update."""
        with self._state_lock:
            self._connected = value

    def _update_node(self, node_id: str, data: dict):
        """Thread-safe node update."""
        with self._state_lock:
            if node_id in self._nodes:
                self._nodes[node_id].update(data)
            else:
                self._nodes[node_id] = data

    def _capture_main_loop(self):
        """Capture reference to the main event loop for thread-safe callbacks."""
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._main_loop = asyncio.get_event_loop()

    async def connect(self) -> bool:
        """Connect to Meshtastic device via serial. Returns True on success."""
        async with self._connection_lock:
            if self._connected:
                return True

            self._capture_main_loop()

            try:
                from meshtastic.serial_interface import SerialInterface
                from pubsub import pub

                logger.info(f"Connecting to Meshtastic on {settings.mesh_serial_port}")

                # Clean up any existing interface first
                if self._interface is not None:
                    try:
                        self._interface.close()
                    except Exception:
                        pass
                    self._interface = None

                # Connect synchronously (meshtastic library is sync)
                loop = asyncio.get_running_loop()
                self._interface = await loop.run_in_executor(
                    None,
                    lambda: SerialInterface(settings.mesh_serial_port)
                )

                # Subscribe to messages only once to prevent leaks
                if not self._subscribed:
                    pub.subscribe(self._on_receive, "meshtastic.receive")
                    pub.subscribe(self._on_connection, "meshtastic.connection.established")
                    pub.subscribe(self._on_disconnect, "meshtastic.connection.lost")
                    self._subscribed = True

                self._set_connected(True)
                self._reconnect_attempt = 0  # Reset on successful connection
                logger.info("Connected to Meshtastic device")

                # Start heartbeat monitoring
                if self._heartbeat_task is None or self._heartbeat_task.done():
                    self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

                # Get initial node list (thread-safe update)
                if self._interface.nodes:
                    with self._state_lock:
                        self._nodes = {
                            node_id: {
                                "num": info.get("num"),
                                "user": info.get("user", {}),
                                "position": info.get("position", {}),
                                "last_heard": info.get("lastHeard"),
                            }
                            for node_id, info in self._interface.nodes.items()
                        }
                    logger.info(f"Found {len(self._nodes)} nodes in mesh")

                return True

            except Exception as e:
                logger.error(f"Failed to connect to Meshtastic: {e}")
                self._set_connected(False)
                # Schedule reconnection
                self._schedule_reconnect()
                return False

    def _schedule_reconnect(self):
        """Schedule a reconnection attempt with exponential backoff."""
        with self._state_lock:
            if self._shutting_down:
                return

        # Note: We check reconnect_task in the main loop thread via _create_reconnect_task
        # to avoid race conditions between checking and creating the task
        if self._main_loop is not None and self._main_loop.is_running():
            self._main_loop.call_soon_threadsafe(
                self._create_reconnect_task
            )

    def _create_reconnect_task(self):
        """Create reconnect task (must be called from main loop thread)."""
        # Double-check in the main loop context
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _heartbeat_loop(self):
        """Periodically verify connection health by checking interface state."""
        while not self._shutting_down:
            try:
                await asyncio.sleep(self.HEARTBEAT_INTERVAL)

                if self._shutting_down:
                    break

                if self._connected and self._interface:
                    # Check if the interface is still responsive
                    try:
                        loop = asyncio.get_running_loop()
                        # Try to access interface properties - will fail if disconnected
                        await asyncio.wait_for(
                            loop.run_in_executor(None, lambda: self._interface.myInfo),
                            timeout=self.HEARTBEAT_TIMEOUT
                        )
                        self._last_activity = datetime.utcnow()
                        logger.debug("Heartbeat OK")
                    except (asyncio.TimeoutError, Exception) as e:
                        logger.warning(f"Heartbeat failed: {e}")
                        self._set_connected(False)
                        self._schedule_reconnect()
                        break

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Heartbeat error: {e}")

    async def _reconnect_loop(self):
        """Attempt to reconnect with exponential backoff and jitter."""
        while not self._connected and not self._shutting_down:
            self._reconnect_attempt += 1

            # Calculate delay with exponential backoff
            delay = min(
                self.INITIAL_RECONNECT_DELAY * (self.RECONNECT_BACKOFF_FACTOR ** (self._reconnect_attempt - 1)),
                self.MAX_RECONNECT_DELAY
            )

            # Add jitter to prevent thundering herd
            jitter = random.uniform(0, delay * self.RETRY_JITTER)
            delay += jitter

            logger.info(f"Reconnection attempt {self._reconnect_attempt} in {delay:.1f}s...")
            await asyncio.sleep(delay)

            if self._shutting_down:
                break

            success = await self.connect()
            if success:
                logger.info("Reconnection successful")
                break

    def _on_receive(self, packet, interface):
        """Handle incoming Meshtastic packet (called from Meshtastic thread)."""
        try:
            decoded = packet.get("decoded", {})
            portnum = decoded.get("portnum")

            # Handle private app messages (our protocol)
            if portnum == "PRIVATE_APP" or portnum == PRIVATE_APP_PORT:
                payload = decoded.get("payload", b"")
                from_node = packet.get("fromId", "unknown")

                # Thread-safe scheduling using captured main loop
                if self._main_loop is not None and not self._main_loop.is_closed():
                    self._main_loop.call_soon_threadsafe(
                        self._schedule_response_handler, from_node, payload
                    )
                else:
                    logger.error("Main event loop not available, cannot handle response")

            # Update node last seen (thread-safe)
            from_id = packet.get("fromId")
            if from_id:
                self._update_node(from_id, {"last_heard": datetime.utcnow().timestamp()})

        except Exception as e:
            logger.error(f"Error handling packet: {e}", exc_info=True)

    def _schedule_response_handler(self, from_node: str, payload: bytes):
        """Schedule the response handler coroutine (called from main loop thread)."""
        asyncio.create_task(
            response_handler.handle_response(from_node, payload, settings.mesh_hmac_secret)
        )

    def _on_connection(self, interface, topic=None):
        """Handle connection established."""
        logger.info("Meshtastic connection established")
        self._set_connected(True)
        self._reconnect_attempt = 0

    def _on_disconnect(self, interface, topic=None):
        """Handle connection lost."""
        logger.warning("Meshtastic connection lost")
        self._set_connected(False)
        self._schedule_reconnect()

    async def send_command(
        self,
        node_id: str,
        command: Command,
        wait_response: bool = True,
        timeout: float = 30.0,
        max_retries: int = 3
    ) -> Optional[Response]:
        """Send a command to a remote node with retry logic and jitter."""
        if not self._connected or self._interface is None:
            logger.error("Not connected to Meshtastic")
            return Response(request_id=command.request_id, ack=False, error="not_connected")

        for attempt in range(max_retries):
            try:
                # Capture interface reference to avoid closure issues
                interface = self._interface
                if interface is None:
                    return Response(request_id=command.request_id, ack=False, error="not_connected")

                # Serialize with HMAC if secret is configured
                # Note: use_binary=False by default for compatibility with JSON-only firmware
                # Set MESH_USE_BINARY_PROTOCOL=true when firmware supports binary format
                payload = command.to_bytes(
                    settings.mesh_hmac_secret,
                    use_binary=settings.mesh_use_binary_protocol
                )

                # Log payload size for monitoring airtime
                logger.info(
                    f"Sending command to {node_id}: {command.cmd.value} "
                    f"(attempt {attempt + 1}/{max_retries}, {len(payload)} bytes)"
                )

                # Send via Meshtastic (sync call in executor)
                # Note: We use a closure that captures the current interface reference
                loop = asyncio.get_running_loop()

                def send_data(iface=interface, data=payload, dest=node_id, hop=settings.mesh_hop_limit):
                    return iface.sendData(
                        data,
                        destinationId=dest,
                        portNum=PRIVATE_APP_PORT,
                        wantAck=True,
                        hopLimit=hop,
                    )

                await loop.run_in_executor(None, send_data)

                if wait_response:
                    response = await response_handler.wait_for_response(
                        command.request_id, timeout=timeout
                    )
                    if response and response.ack:
                        return response

                    # Retry with exponential backoff + jitter
                    if attempt < max_retries - 1:
                        base_delay = 2 ** attempt
                        jitter = random.uniform(0, base_delay * self.RETRY_JITTER)
                        await asyncio.sleep(base_delay + jitter)
                        continue
                    return response

                return Response(request_id=command.request_id, ack=True)

            except Exception as e:
                logger.error(f"Error sending command: {e}")
                if attempt < max_retries - 1:
                    base_delay = 2 ** attempt
                    jitter = random.uniform(0, base_delay * self.RETRY_JITTER)
                    await asyncio.sleep(base_delay + jitter)
                    continue
                return Response(request_id=command.request_id, ack=False, error=str(e))

        return Response(request_id=command.request_id, ack=False, error="max_retries_exceeded")

    async def valve_open(self, node_id: str, channel: int) -> Optional[Response]:
        """Open a valve on a remote node."""
        command = Command.valve_open(channel)
        return await self.send_command(node_id, command)

    async def valve_close(self, node_id: str, channel: int) -> Optional[Response]:
        """Close a valve on a remote node."""
        command = Command.valve_close(channel)
        return await self.send_command(node_id, command)

    async def valve_status(self, node_id: str, channel: int) -> Optional[Response]:
        """Get valve status from a remote node."""
        command = Command.valve_status(channel)
        return await self.send_command(node_id, command)

    async def vfd_start(self, node_id: str) -> Optional[Response]:
        """Start the VFD on a remote node."""
        command = Command.vfd_start()
        return await self.send_command(node_id, command)

    async def vfd_stop(self, node_id: str) -> Optional[Response]:
        """Stop the VFD on a remote node."""
        command = Command.vfd_stop()
        return await self.send_command(node_id, command)

    async def vfd_set_frequency(self, node_id: str, frequency: float) -> Optional[Response]:
        """Set VFD frequency on a remote node."""
        command = Command.vfd_set_frequency(frequency)
        return await self.send_command(node_id, command)

    async def vfd_status(self, node_id: str) -> Optional[Response]:
        """Get VFD status from a remote node."""
        command = Command.vfd_status()
        return await self.send_command(node_id, command)

    async def ping(self, node_id: str) -> Optional[Response]:
        """Ping a remote node."""
        command = Command.ping()
        return await self.send_command(node_id, command, timeout=10.0, max_retries=1)

    async def disconnect(self):
        """Gracefully disconnect from Meshtastic device."""
        self._shutting_down = True

        # Cancel heartbeat task if running
        if self._heartbeat_task and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass

        # Cancel reconnect task if running
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass

        async with self._connection_lock:
            if self._interface:
                try:
                    # Unsubscribe from pubsub to allow fresh subscriptions on reconnect
                    if self._subscribed:
                        from pubsub import pub
                        try:
                            pub.unsubscribe(self._on_receive, "meshtastic.receive")
                            pub.unsubscribe(self._on_connection, "meshtastic.connection.established")
                            pub.unsubscribe(self._on_disconnect, "meshtastic.connection.lost")
                        except Exception:
                            pass
                        self._subscribed = False

                    self._interface.close()
                except Exception as e:
                    logger.error(f"Error closing interface: {e}")
                finally:
                    self._interface = None
                    self._set_connected(False)


# Global mesh client instance
mesh_client = MeshClient()
