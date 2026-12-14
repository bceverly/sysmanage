# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
WebSocket connection manager for handling real-time bidirectional communication
with SysManage agents across the fleet.

Architectural invariant:
  The direct ``send_*`` / ``broadcast_*`` methods on
  ``ServerConnectionManager`` are queue-drain-only.  Every server-
  originated message must first be persisted to ``message_queue`` via
  ``QueueOperations.enqueue_message``; ``backend/websocket/outbound_processor.py``
  is the single sanctioned consumer that calls these methods to
  actually deliver.  The ``@_drain_only`` decorator below enforces
  this at runtime -- any caller outside the outbound processor (or
  the connection manager itself, for internal recursion) raises
  ``RuntimeError`` so the queue-first contract cannot be silently
  bypassed.  Tests are allowlisted so unit tests of the manager
  itself still pass.
"""

import asyncio
import functools
import inspect
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import WebSocket
from websockets.exceptions import ConnectionClosed

from backend.security.client_address import request_client_address
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# ROADMAP 28.23: longest a send waits for a connection's channel handshake
# (pq_link times the handshake out at 30 seconds).
CHANNEL_WAIT_SECONDS = 35


# Module names from which direct send/broadcast is sanctioned.
# Everything else must enqueue via QueueOperations.enqueue_message.
_DRAIN_ALLOWLIST_PREFIXES = (
    "backend.websocket.connection_manager",  # internal recursion (send_to_hostname → send_to_agent)
    "backend.websocket.outbound_processor",  # the sanctioned drain
)


def _is_drain_allowed_caller(caller_module: str) -> bool:
    """Allow the outbound processor, the manager itself (recursion),
    and any test module (``test_*`` or ``tests.*``)."""
    if any(caller_module.startswith(p) for p in _DRAIN_ALLOWLIST_PREFIXES):
        return True
    if caller_module.startswith("tests."):
        return True
    if ".tests." in caller_module:
        return True
    # pytest discovers ``test_foo.py`` modules with the same name as
    # their top-level package; allow those too.
    leaf = caller_module.rsplit(".", 1)[-1]
    return leaf.startswith("test_")


# Hot-path cache: every send/broadcast call lands in ``_drain_only``'s
# wrapper, and the queue drain in particular calls ``send_to_host``
# once per delivered message.  ``inspect.stack()`` walks the entire
# frame stack AND reads source-context lines from disk for each frame,
# which adds a 3-6x regression to median response time when the drain
# is busy.  Cache the caller's bytecode object (``f_code``, identity-
# comparable, unique per function definition) once it has been verified
# as a legitimate drain caller, then skip the module-name lookup on
# every subsequent call from the same site.  Negative results aren't
# cached -- a forbidden caller raises and never reaches the add().
_DRAIN_ALLOWED_CODES: set = set()


def _drain_only(method):
    """Decorator: restrict the decorated coroutine method to
    queue-drain callers.  See module docstring."""

    @functools.wraps(method)
    async def wrapper(*args, **kwargs):
        # ``inspect.currentframe().f_back`` is O(1) and skips the
        # source-reading that ``inspect.stack()`` does internally.
        caller_frame = inspect.currentframe().f_back
        if caller_frame is None:
            # Defensive: ``currentframe()`` can return ``None`` on
            # interpreters built without frame support.  Fall through
            # without enforcement -- better than crashing.
            return await method(*args, **kwargs)
        code_id = caller_frame.f_code
        if code_id in _DRAIN_ALLOWED_CODES:
            return await method(*args, **kwargs)
        caller_module = caller_frame.f_globals.get("__name__", "")
        if not _is_drain_allowed_caller(caller_module):
            raise RuntimeError(
                f"connection_manager.{method.__name__} is queue-drain-only; "
                f"caller {caller_module!r} must enqueue via "
                f"QueueOperations.enqueue_message instead. See "
                f"backend/api/broadcast.py for the canonical pattern."
            )
        _DRAIN_ALLOWED_CODES.add(code_id)
        return await method(*args, **kwargs)

    return wrapper


class AgentConnection:
    """Represents a single agent WebSocket connection."""

    def __init__(self, websocket: WebSocket, agent_id: str = None):
        self.websocket = websocket
        self.agent_id = agent_id or str(uuid.uuid4())
        self.hostname = None
        self.ipv4 = None
        self.ipv6 = None
        self.platform = None
        self.connected_at = datetime.now(timezone.utc).replace(tzinfo=None)
        self.last_seen = datetime.now(timezone.utc).replace(tzinfo=None)
        self.pending_commands = []
        # The client certificate nginx forwarded on the upgrade request
        # (X-SSL-Client-Cert), checked at SYSTEM_INFO (agent mutual TLS, 25.10).
        self.client_cert_header = None
        # ROADMAP 28.23: cleared while the first frame decides whether this
        # connection runs the post-quantum channel (pq_link.open_channel).  A
        # send in that window waits: written mid-handshake it would break the
        # handshake, and dropped it would be marked delivered by the queue.
        self.channel_ready = asyncio.Event()
        self.channel_ready.set()
        # The address this connection came from, as the token binding resolves
        # it (behind nginx, the trusted proxy's X-Forwarded-For hop).  It is
        # the host's public IP (services/host_public_address.py, 2026-12-14).
        self.peer_address = None

    async def send_message(self, message: dict):
        """Send a message to this agent."""
        if not self.channel_ready.is_set():
            try:
                await asyncio.wait_for(self.channel_ready.wait(), CHANNEL_WAIT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning(
                    "Connection %s did not finish its channel handshake; not sent",
                    self.agent_id,
                )
                return False
        try:
            # t1 of the clock measurement (Phase 23.3): stamped HERE, at the
            # socket write, on a copy -- callers may reuse their dict.
            if isinstance(message, dict):
                message = {**message, "clock": {"t1": time.time()}}
            await self.websocket.send_text(json.dumps(message))
            return True
        except ConnectionClosed as e:
            # WebSocket connection closed - this is a communication error that warrants disconnection
            logger.exception(
                "WEBSOCKET_COMMUNICATION_ERROR: Connection closed during send to agent %s: %s",
                getattr(self, "hostname", "unknown"),
                e,
            )
            return False
        except (OSError, RuntimeError) as e:
            # Network/system level communication errors - warrants disconnection
            logger.exception(
                "WEBSOCKET_COMMUNICATION_ERROR: Network/system error sending to agent %s: %s",
                getattr(self, "hostname", "unknown"),
                e,
            )
            return False
        except (TypeError, ValueError) as e:
            # Protocol/data errors - message format issues, don't disconnect
            logger.warning(
                "WEBSOCKET_PROTOCOL_ERROR: Invalid message format to agent %s (connection stays active): %s",
                getattr(self, "hostname", "unknown"),
                e,
            )
            return True  # Return True to avoid triggering disconnection
        except Exception as e:
            # Generic connection errors should trigger disconnection
            error_msg = str(e)
            if (
                "connection" in error_msg.lower()
                or "network" in error_msg.lower()
                or "timeout" in error_msg.lower()
            ):
                # Network/connection related errors - warrants disconnection
                logger.exception(
                    "WEBSOCKET_COMMUNICATION_ERROR: Connection error sending to agent %s: %s",
                    getattr(self, "hostname", "unknown"),
                    e,
                )
                return False

            # Other unknown errors - log as protocol error and don't disconnect to be safe
            logger.warning(
                "WEBSOCKET_PROTOCOL_ERROR: Unknown error sending to agent %s (connection stays active): %s",
                getattr(self, "hostname", "unknown"),
                e,
            )
            return True  # Return True to avoid triggering disconnection

    def update_info(
        self,
        hostname: str = None,
        ipv4: str = None,
        ipv6: str = None,
        platform: str = None,
    ):
        """Update agent information."""
        if hostname:
            self.hostname = hostname
        if ipv4:
            self.ipv4 = ipv4
        if ipv6:
            self.ipv6 = ipv6
        if platform:
            self.platform = platform
        self.last_seen = datetime.now(timezone.utc).replace(tzinfo=None)


def _seen_address(websocket) -> Optional[str]:
    """The client address of ``websocket`` (request_client_address), or None
    when it cannot be read."""
    try:
        address = request_client_address(websocket)
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    return address if isinstance(address, str) and address != "unknown" else None


class ConnectionManager:
    """Manages all active WebSocket connections to agents."""

    def __init__(self):
        # Map of agent_id -> AgentConnection
        self.active_connections: Dict[str, AgentConnection] = {}
        # Map of hostname -> agent_id for quick lookup
        self.hostname_to_agent: Dict[str, str] = {}
        self._command_queue = asyncio.Queue()

    async def connect(
        self, websocket: WebSocket, agent_id: str = None
    ) -> AgentConnection:
        """Accept a new agent connection."""
        await websocket.accept()
        connection = AgentConnection(websocket, agent_id)
        connection.peer_address = _seen_address(websocket)
        self.active_connections[connection.agent_id] = connection
        # Agent connected
        return connection

    def disconnect(self, agent_id: str):
        """Remove an agent connection."""
        if agent_id in self.active_connections:
            connection = self.active_connections[agent_id]
            hostname = connection.hostname
            logger.info("Disconnecting agent %s with hostname %s", agent_id, hostname)

            del self.active_connections[agent_id]
            # Only this connection's own mapping goes.  An agent that
            # reconnects registers its new connection before the server
            # notices the old one closed; dropping the hostname mapping then
            # unrouted the NEW connection, so every command to that host sat
            # in the queue until it expired while the host kept reporting in
            # (production, mail.archive, 2026-10-30 22:32 to 2026-10-31 10:42).
            if hostname and self.hostname_to_agent.get(hostname) == agent_id:
                logger.info("Removing hostname mapping: %s -> %s", hostname, agent_id)
                del self.hostname_to_agent[hostname]
                self._remap_hostname(hostname)
            elif hostname:
                logger.info(
                    "Keeping hostname mapping %s -> %s (a newer connection)",
                    hostname,
                    self.hostname_to_agent.get(hostname),
                )

            # A count, not the list: every connected hostname on every
            # disconnect was ~125 KB a line at 5,000 agents (Phase 22).
            logger.info(
                "Agent %s disconnected. %d hostnames remain",
                agent_id,
                len(self.hostname_to_agent),
            )

    def _remap_hostname(self, hostname: str) -> None:
        """Point ``hostname`` at its newest remaining live connection, if any."""
        live = [
            (conn.connected_at, other_id)
            for other_id, conn in self.active_connections.items()
            if conn.hostname == hostname
        ]
        if live:
            self.hostname_to_agent[hostname] = max(live)[1]
            logger.info(
                "Hostname mapping %s now -> %s",
                hostname,
                self.hostname_to_agent[hostname],
            )

    def register_agent(  # pylint: disable=too-many-positional-arguments
        self,
        agent_id: str,
        hostname: str,
        ipv4: str = None,
        ipv6: str = None,
        platform: str = None,
    ):
        """Register agent details for lookup."""
        logger.info(
            "Registering agent %s with hostname %s", agent_id, sanitize_log(hostname)
        )

        if agent_id in self.active_connections:
            connection = self.active_connections[agent_id]
            connection.update_info(hostname, ipv4, ipv6, platform)
            if hostname:
                logger.info(
                    "Adding hostname mapping: %s -> %s",
                    sanitize_log(hostname),
                    agent_id,
                )
                self.hostname_to_agent[hostname] = agent_id
                logger.info(
                    "Agent %s registered. %d hostnames registered",
                    agent_id,
                    len(self.hostname_to_agent),
                )
            return connection

        logger.warning(
            "Cannot register agent %s - agent_id not in active_connections", agent_id
        )
        return None

    @_drain_only
    async def send_to_agent(self, agent_id: str, message: dict) -> bool:
        """Send a message to a specific agent.  Queue-drain-only -- see module docstring."""
        if agent_id in self.active_connections:
            connection = self.active_connections[agent_id]
            return await connection.send_message(message)
        return False

    @_drain_only
    async def send_to_hostname(self, hostname: str, message: dict) -> bool:
        """Send a message to an agent by hostname (case-insensitive).  Queue-drain-only."""
        logger.debug("send_to_hostname called for hostname: %s", hostname)

        # Try exact match first
        if hostname in self.hostname_to_agent:
            agent_id = self.hostname_to_agent[hostname]
            logger.info(
                "Found agent_id %s for hostname %s (exact match)", agent_id, hostname
            )
            return await self.send_to_agent(agent_id, message)

        # Try case-insensitive match
        hostname_lower = hostname.lower()
        for registered_hostname, agent_id in self.hostname_to_agent.items():
            if registered_hostname.lower() == hostname_lower:
                logger.info(
                    "Found agent_id %s for hostname %s (case-insensitive match with %s)",
                    agent_id,
                    hostname,
                    registered_hostname,
                )
                return await self.send_to_agent(agent_id, message)

        logger.warning("Hostname %s not found in hostname_to_agent mapping", hostname)
        return False

    @_drain_only
    async def send_to_host(self, host_id: str, message: dict) -> bool:
        """Send a message to an agent by database host ID.  Queue-drain-only.

        The host row is resolved on the partition that actually owns it: under
        multi-tenancy a host lives in its tenant database, NOT the bootstrap DB
        (which holds zero host rows), so a bootstrap-only lookup would miss it
        and report the agent as disconnected even while it is happily connected.
        ``tenant_engine_for_host`` returns the tenant engine, or ``None`` for a
        bootstrap/single-tenant host -- in which case we fall back to the default
        engine and behavior is unchanged.
        """
        # Import here to avoid circular imports
        from sqlalchemy.orm import sessionmaker

        from backend.persistence.db import get_engine
        from backend.persistence.models import Host
        from backend.persistence.partitions import tenant_engine_for_host

        try:
            engine = tenant_engine_for_host(host_id) or get_engine()
        except Exception:  # pylint: disable=broad-exception-caught
            # Host→tenant routing failed (e.g. registry unreachable). Do not
            # guess a partition -- surface it and leave the message queued so a
            # later drain retries once routing recovers.
            logger.exception(
                "send_to_host: could not resolve the tenant database for host "
                "%s; leaving the message queued for retry",
                sanitize_log(str(host_id)),
            )
            return False

        session_local = sessionmaker(autocommit=False, autoflush=False, bind=engine)

        with session_local() as session:
            host = session.query(Host).filter(Host.id == host_id).first()
            if host and host.fqdn:
                return await self.send_to_hostname(host.fqdn, message)
        return False

    @_drain_only
    async def broadcast_to_all(self, message: dict) -> int:
        """Broadcast a message to all connected agents.  Queue-drain-only."""
        successful_sends = 0
        failed_agents = []

        for agent_id, connection in self.active_connections.items():
            if await connection.send_message(message):
                successful_sends += 1
            else:
                failed_agents.append(agent_id)

        # Clean up failed connections
        for agent_id in failed_agents:
            self.disconnect(agent_id)

        return successful_sends

    @_drain_only
    async def broadcast_to_platform(self, platform: str, message: dict) -> int:
        """Broadcast a message to all agents of a specific platform.  Queue-drain-only."""
        successful_sends = 0
        failed_agents = []

        for agent_id, connection in self.active_connections.items():
            if connection.platform == platform:
                if await connection.send_message(message):
                    successful_sends += 1
                else:
                    failed_agents.append(agent_id)

        # Clean up failed connections
        for agent_id in failed_agents:
            self.disconnect(agent_id)

        return successful_sends

    @_drain_only
    async def broadcast_to_tagged(self, tag_id, message: dict) -> int:
        """Phase 8.5: broadcast to every connected agent whose host (queue-drain-only)
        carries the given tag.  Resolves the tag → host_ids set in ONE
        DB query, then iterates active connections in memory; never
        does per-host queries.

        Returns the count of agents that successfully received the
        message.  Agents that fail to receive are disconnected so the
        next broadcast doesn't double-fail on them."""
        from sqlalchemy.orm import sessionmaker  # local import -- keeps the

        from backend.persistence import db, models  # module import graph tidy

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db.get_engine()
        )
        with session_local() as session:
            tagged_host_ids = {
                row[0]
                for row in session.query(models.HostTag.host_id)
                .filter(models.HostTag.tag_id == tag_id)
                .all()
            }
            # Map tagged host_ids → active hostnames so we can match
            # against the in-memory connection table without another DB hit.
            tagged_fqdns = {
                str(host.fqdn).lower()
                for host in session.query(models.Host)
                .filter(models.Host.id.in_(tagged_host_ids))
                .all()
            }

        if not tagged_fqdns:
            return 0

        successful_sends = 0
        failed_agents = []
        for agent_id, connection in self.active_connections.items():
            if (connection.hostname or "").lower() in tagged_fqdns:
                if await connection.send_message(message):
                    successful_sends += 1
                else:
                    failed_agents.append(agent_id)

        for agent_id in failed_agents:
            self.disconnect(agent_id)

        return successful_sends

    def get_active_agents(self) -> List[dict]:
        """Get list of all active agents with their details."""
        return [
            {
                "agent_id": agent_id,
                "hostname": conn.hostname,
                "ipv4": conn.ipv4,
                "ipv6": conn.ipv6,
                "platform": conn.platform,
                "connected_at": conn.connected_at.isoformat(),
                "last_seen": conn.last_seen.isoformat(),
            }
            for agent_id, conn in self.active_connections.items()
        ]

    def get_agent_by_hostname(self, hostname: str) -> Optional[dict]:
        """Get agent details by hostname."""
        if hostname in self.hostname_to_agent:
            agent_id = self.hostname_to_agent[hostname]
            if agent_id in self.active_connections:
                conn = self.active_connections[agent_id]
                return {
                    "agent_id": agent_id,
                    "hostname": conn.hostname,
                    "ipv4": conn.ipv4,
                    "ipv6": conn.ipv6,
                    "platform": conn.platform,
                    "connected_at": conn.connected_at.isoformat(),
                    "last_seen": conn.last_seen.isoformat(),
                }
        return None


# Global connection manager instance
connection_manager = ConnectionManager()
