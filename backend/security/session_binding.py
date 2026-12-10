# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Bind an agent's session to the host whose key earned its connection token
(ROADMAP 28.4 / 28.23).

A host with an ML-DSA key on record (``host.agent_pq_key``,
``agent_pq_auth``) gets a connection token only with a fresh proof from that
key.  But ``/agent/auth`` also hands tokens to callers that name no host --
first registration needs them -- and on the WebSocket and the poll a host is
identified by the ``host_id`` / ``host_token`` its messages carry.  So a
stolen host token plus any anonymous connection token used to be enough to
speak as the host, which is exactly what the agent key was meant to stop
(found 2026-12-10).

A connection token now names the host it was issued to (when the request
proved one), and a session that speaks as a key-enrolled host must hold a
token issued to that host.  Anything else is refused: the WebSocket is closed
with 4001 (the agent drops its token and asks for a new one, which is how a
legitimate agent holding a token from before this change recovers) and the
poll gets 401.  Hosts without a key on record are unaffected.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any, Optional

from backend.i18n import _
from backend.persistence.models import Host
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.session_binding")

CLOSE_CODE = 4001  # the agent's cue to fetch a new connection token


def _uuid(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def claimed_host_id(raw_message: Any) -> Optional[str]:
    """The host a WebSocket message speaks as (its data's ``host_id``)."""
    if not isinstance(raw_message, dict):
        return None
    data = raw_message.get("data")
    claimed = data.get("host_id") if isinstance(data, dict) else None
    return _uuid(claimed or raw_message.get("host_id"))


def key_enrolled(host_id: str) -> bool:
    """Whether the host has an ML-DSA key on record.  Never raises."""
    from backend.security.agent_pq_auth import (  # pylint: disable=import-outside-toplevel
        _session_for,
    )

    try:
        session = _session_for(host_id)
        try:
            host = session.query(Host).filter(Host.id == uuid.UUID(host_id)).first()
            return bool(host is not None and getattr(host, "agent_pq_key", None))
        finally:
            session.close()
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.error("Could not read host %s's agent key: %s", host_id, error)
        return False


def bound(host: Any, token_host_id: Optional[str]) -> bool:
    """Whether a session holding a token issued to ``token_host_id`` may act
    as ``host`` (a Host row)."""
    if host is None or not getattr(host, "agent_pq_key", None):
        return True
    return _uuid(token_host_id) == _uuid(getattr(host, "id", None))


async def _close(connection) -> None:
    try:
        await connection.websocket.close(
            code=CLOSE_CODE,
            reason=_("Invalid or expired connection token"),
        )
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.debug("Closing the unbound session failed: %s", error)


def enforced(connection) -> bool:
    """Whether ``connection`` is a WebSocket session whose token was read
    (agent_connect marks it).  Polls are bound in agent_poll._verify_host."""
    return getattr(connection, "binding_enforced", False) is True


async def system_info_refused(connection, host) -> bool:
    """Close ``connection`` and return True when its SYSTEM_INFO proved a
    key-enrolled host its connection token was not issued to.  This is where
    a session becomes a host, whatever the claim named it by."""
    if not enforced(connection):
        return False
    if bound(host, getattr(connection, "token_host_id", None)):
        return False
    logger.warning(
        "Refused agent session as host %s: its connection token was not "
        "issued to that host, and the host has an agent key on record",
        getattr(host, "id", None),
    )
    await _close(connection)
    return True


async def refuse_unbound(raw_message: Any, connection) -> bool:
    """Close ``connection`` and return True when this message speaks as a
    key-enrolled host its connection token was not issued to."""
    claimed = claimed_host_id(raw_message)
    if claimed is None or not enforced(connection):
        return False
    if _uuid(getattr(connection, "token_host_id", None)) == claimed:
        return False
    keyless = getattr(connection, "keyless_hosts", None)
    if keyless is not None and claimed in keyless:
        return False
    if not await asyncio.to_thread(key_enrolled, claimed):
        connection.keyless_hosts = (keyless or set()) | {claimed}
        return False
    logger.warning(
        "Refused agent session speaking as host %s: its connection token was "
        "not issued to that host, and the host has an agent key on record",
        claimed,
    )
    await _close(connection)
    return True
