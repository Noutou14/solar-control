"""Meshtastic client for communicating with RAK4631 nodes."""

import asyncio
import logging
from typing import Optional, Dict, Any
from datetime import datetime

from app.config import get_settings
from app.mesh.protocol import Command, Response, PRIVATE_APP_PORT
from app.mesh.handlers import response_handler

logger = logging.getLogger(__name__)
settings = get_settings()


class MeshClient:
    """Meshtastic mesh network client."""

    def __init__(self):
        self._interface = None
        self._connected = False
        self._subscribed = False  # Track subscription state to prevent leaks
        self._nodes: Dict[str, Any] = {}
        self._reconnect_task: Optional[asyncio.Task] = None
        self._connection_lock = asyncio.Lock()  # Prevent race conditions
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None  # Capture main loop

    @property
    def connected(self) -> bool:
        """Check if connected to Meshtastic device."""
        return self._connected

    @property
    def nodes(self) -> Dict[str, Any]:
        """Get known mesh nodes."""
        return self._nodes.copy()

    def _capture_main_loop(self):
        """Capture reference to the main event loop for thread-safe callbacks."""
        try:
            self._main_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._main_loop = asyncio.get_event_loop()

    async def connect(self):
        """Connect to Meshtastic device via serial."""
        async with self._connection_lock:
            if self._connected:
                return

            # Capture the main event loop for thread-safe callbacks
            self._capture_main_loop()

            try:
                # Import here to avoid issues if meshtastic not installed
                from meshtastic.serial_interface import SerialInterface
                from pubsub import pub

                logger.info(f"Connecting to Meshtastic on {settings.mesh_serial_port}")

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

                self._connected = True
                logger.info("Connected to Meshtastic device")

                # Get initial node list
                if self._interface.nodes:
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

            except Exception as e:
                logger.error(f"Failed to connect to Meshtastic: {e}")
                self._connected = False
                # Schedule reconnection
                self._schedule_reconnect()

    def _schedule_reconnect(self):
        """Schedule a reconnection attempt."""
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._reconnect_loop())

    async def _reconnect_loop(self):
        """Attempt to reconnect periodically."""
        while not self._connected:
            logger.info("Attempting to reconnect to Meshtastic...")
            await asyncio.sleep(10)
            await self.connect()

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
                if self._main_loop is not None:
                    # Schedule coroutine in the main event loop thread-safely
                    self._main_loop.call_soon_threadsafe(
                        self._schedule_response_handler, from_node, payload
                    )
                else:
                    logger.error("Main event loop not captured, cannot handle response")

            # Update node last seen
            from_id = packet.get("fromId")
            if from_id and from_id in self._nodes:
                self._nodes[from_id]["last_heard"] = datetime.utcnow().timestamp()

        except Exception as e:
            logger.error(f"Error handling packet: {e}")

    def _schedule_response_handler(self, from_node: str, payload: bytes):
        """Schedule the response handler coroutine (called from main loop thread)."""
        asyncio.create_task(
            response_handler.handle_response(from_node, payload, settings.mesh_hmac_secret)
        )

    def _on_connection(self, interface, topic=None):
        """Handle connection established."""
        logger.info("Meshtastic connection established")
        self._connected = True

    def _on_disconnect(self, interface, topic=None):
        """Handle connection lost."""
        logger.warning("Meshtastic connection lost")
        self._connected = False
        self._schedule_reconnect()

    async def send_command(
        self,
        node_id: str,
        command: Command,
        wait_response: bool = True,
        timeout: float = 30.0,
        max_retries: int = 3
    ) -> Optional[Response]:
        """Send a command to a remote node with retry logic."""
        if not self._connected or self._interface is None:
            logger.error("Not connected to Meshtastic")
            return None

        for attempt in range(max_retries):
            try:
                # Serialize with HMAC if secret is configured
                payload = command.to_bytes(settings.mesh_hmac_secret)

                logger.info(f"Sending command to {node_id}: {command.cmd.value} (attempt {attempt + 1}/{max_retries})")

                # Send via Meshtastic (sync call in executor)
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    None,
                    lambda: self._interface.sendData(
                        payload,
                        destinationId=node_id,
                        portNum=PRIVATE_APP_PORT,
                        wantAck=True,
                        hopLimit=settings.mesh_hop_limit,
                    )
                )

                if wait_response:
                    response = await response_handler.wait_for_response(
                        command.request_id, timeout=timeout
                    )
                    if response and response.ack:
                        return response
                    # Retry on failure
                    if attempt < max_retries - 1:
                        await asyncio.sleep(2 ** attempt)  # Exponential backoff
                        continue
                    return response

                return Response(request_id=command.request_id, ack=True)

            except Exception as e:
                logger.error(f"Error sending command: {e}")
                if attempt < max_retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                return Response(request_id=command.request_id, ack=False, error=str(e))

        return None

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
        """Disconnect from Meshtastic device."""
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
                            pass  # Ignore unsubscribe errors
                        self._subscribed = False

                    self._interface.close()
                except Exception as e:
                    logger.error(f"Error closing interface: {e}")
                finally:
                    self._interface = None
                    self._connected = False


# Global mesh client instance
mesh_client = MeshClient()
