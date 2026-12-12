# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The upgrade lane: how "refuse agents without the channel" lets them upgrade.

With the post-quantum channel required (28.23), an agent that cannot open it
-- older than the channel, or with no ML-KEM / ML-DSA in its crypto library --
is not cut off.  Cut off, it could not even be sent the agent update that
fixes it; an admin would have to visit every such host by hand.  Instead its
WebSocket is admitted to this lane:

* outbound, the server sends it only ``update_agent`` (a signed command: a
  middleman can read it, not forge or alter it); everything else waits in the
  queue, untouched, until the agent comes back with the channel;
* inbound, it takes only what identifies the host and keeps it shown as up --
  ``system_info``, heartbeats and command acknowledgments; every report is
  refused (``rejected``, so the agent stops resending it), since a middleman
  could have written it;
* new registrations, polling and the backup secrets stay refused outright
  (``agent_poll.refuse_plain_if_required``): a host has to be on a current
  agent to join, and no secret ever leaves without the channel.

The host shows "upgrade only" in Settings -> Configuration and in the banner
until its agent is updated; turning the requirement off ends the lane.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Iterable, List, Optional

from backend.websocket import delivery_confirmation as delivery
from backend.websocket.messages import MessageType

logger = logging.getLogger(__name__)

# Messages a lane connection may send: enough to say which host it is, keep it
# shown as up, and acknowledge the update command.
INBOUND = frozenset(
    {
        MessageType.SYSTEM_INFO.value,
        MessageType.HEARTBEAT.value,
        MessageType.COMMAND_ACKNOWLEDGMENT.value,
    }
)
# The only commands a lane connection is sent.
COMMANDS = frozenset({"update_agent"})
# Held messages are looked at again this often (their expiry still bounds them).
RECHECK_SECONDS = 300


def admit(connection: Any) -> None:
    """Log a connection entering the lane (``upgrade_only`` decides it)."""
    logger.warning(
        "Post-quantum channel required: connection %s did not open it and may "
        "only receive the agent update until its agent is upgraded",
        getattr(connection, "agent_id", None),
    )


def upgrade_only(connection: Any) -> bool:
    """In the lane: it did not open the channel and the channel is required.

    Decided per message, not once at connect: the switch takes effect for
    connections already open, both ways (found 2026-12-11: turning it off
    left connected agents in the lane until they reconnected, and turning it
    on left connected plain agents out of it).  ``pq_channel`` is set by
    pq_link._open for every agent connection; anything else is not an agent.
    """
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket import pq_link

    return getattr(connection, "pq_channel", None) is False and pq_link.required()


async def refuse(raw_message: Any, connection: Any) -> bool:
    """True (and the agent told ``rejected``) for a message the lane drops."""
    if not upgrade_only(connection) or not isinstance(raw_message, dict):
        return False
    message_type = raw_message.get("message_type")
    if message_type in INBOUND:
        return False
    logger.info(
        "Upgrade lane: %s from connection %s not stored (no post-quantum channel)",
        message_type,
        getattr(connection, "agent_id", None),
    )
    await delivery.confirm(connection, raw_message.get("message_id"), delivery.REJECTED)
    return True


def _command_type(message_data: Optional[str]) -> Optional[str]:
    try:
        payload = json.loads(message_data or "{}")
    except (TypeError, ValueError):
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    return data.get("command_type") if isinstance(data, dict) else None


def outbound_allowed(message_type: str, message_data: Optional[str]) -> bool:
    return message_type == "command" and _command_type(message_data) in COMMANDS


def _lane_connection(host: Any) -> Optional[Any]:
    """This process's live connection for ``host``, when it is in the lane."""
    # pylint: disable-next=import-outside-toplevel
    from backend.websocket.connection_manager import connection_manager

    # Matched as outbound_processor._connected matches it: fqdn, any case.
    name = (getattr(host, "fqdn", None) or "").lower()
    # No await in this loop: the map cannot change under it.
    for hostname, agent_id in connection_manager.hostname_to_agent.items():
        connection = connection_manager.active_connections.get(agent_id)
        if hostname.lower() == name and connection is not None:
            return connection if upgrade_only(connection) else None
    return None


def hold(host: Any, messages: Iterable[Any], now: datetime) -> List[Any]:
    """The messages to send now; the rest wait while ``host`` is in the lane."""
    messages = list(messages)
    if not messages or _lane_connection(host) is None:
        return messages
    held = [m for m in messages if not outbound_allowed(m.message_type, m.message_data)]
    if held:
        not_before = now + timedelta(seconds=RECHECK_SECONDS)
        for message in held:
            message.scheduled_at = not_before
        logger.info(
            "Upgrade lane: holding %d message(s) for %s until its agent opens "
            "the post-quantum channel",
            len(held),
            getattr(host, "fqdn", None),
        )
    return [m for m in messages if outbound_allowed(m.message_type, m.message_data)]
