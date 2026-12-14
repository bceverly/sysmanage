# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A host's public IP: the address the server sees its agent connect from.

Agents used to ask api.ipify.org, ifconfig.co and icanhazip.com for their own
public IP and report it in every heartbeat.  They no longer do (Bryan
2026-12-14): no agent asks a third party anything about itself.  Instead the
WebSocket handshake records the address the connection came from --
``request_client_address``, the same real-client resolution the rate limiter
and the token binding use (behind nginx, the right-most ``X-Forwarded-For``
hop the trusted proxy appended) -- and the first full heartbeat of each
connection stores it in ``host.public_ip``, where the agent-reported value
went, then resolves it to a location (geolocation_service; off for third
parties unless an admin turned the ipapi.co fallback on).  An agent on the
HTTP polling transport is recorded the same way from each poll's address.
The agent does not need the value itself, so nothing sends it back.

Compatibility: an older agent still sends ``public_ip``; it is ignored -- the
address the server saw cannot be chosen by the agent, and the old value came
from a third party.  A newer agent with an older server simply sends none, and
that server leaves the host's columns alone.

Only a public, routable address is a public IP.  An agent on the server's own
network connects from a private address; then the host has no known public IP
and the column is cleared rather than left holding a third party's old answer.
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# An address that resolved to no location is tried again after this long.
RETRY_SECONDS = 6 * 3600


def seen_address(connection) -> Optional[str]:
    """The address this connection came from, or None (a queued message's
    mock connection, or a connection made before the address was recorded)."""
    address = getattr(connection, "peer_address", None)
    return address if isinstance(address, str) and address else None


def _settled(host, address: str) -> bool:
    """Nothing to do: the address is the one on file, and it was resolved, or
    its last try was recent (an unresolvable address -- no GeoLite2 database
    -- is not retried on every poll)."""
    if host.public_ip != address:
        return False
    if host.geo_country_code is not None:
        return True
    tried = host.public_ip_resolved_at
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return tried is not None and (now - tried).total_seconds() < RETRY_SECONDS


def _needs_lookup(host, address: Optional[str]) -> bool:
    """Record ``address`` on ``host``; True when it should be resolved to a
    location.  Database work only; the cheap checks come before the tag query
    because the polling transport calls this on every poll."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services.geolocation_service import (  # noqa: PLC0415
        NO_GEO_TRACK_TAG,
        is_internal_ip,
    )

    if address is None:
        return False
    if is_internal_ip(address):
        if host.public_ip is not None:
            logger.debug(
                "Host %s connects from a private address; no public IP known",
                host.fqdn,
            )
            host.public_ip = None
            host.public_ip_resolved_at = None
        return False
    if _settled(host, address):
        return False
    # Privacy opt-out: a host tagged no_geo_track keeps no public IP and is
    # never looked up (Phase 12.7).
    if host.tags.filter_by(name=NO_GEO_TRACK_TAG).first() is not None:
        return False
    host.public_ip = address
    host.public_ip_resolved_at = datetime.now(timezone.utc).replace(tzinfo=None)
    return True


def _apply(host, geo) -> None:
    if geo is not None:
        host.geo_country_code = geo.country_code
        host.geo_subdivision_code = geo.subdivision_code
        host.geo_city = geo.city
        host.geo_latitude = geo.latitude
        host.geo_longitude = geo.longitude


def _lookup_failed(address: Optional[str], error: Exception) -> None:
    # A failed lookup never derails the caller: the address is stored, the
    # location stays as it was until a later lookup succeeds.
    logger.debug("Geo lookup for %s failed: %s", sanitize_log(address), error)


async def note_seen_address(host, connection) -> None:
    """Heartbeat path: store the connection's public address on ``host`` and
    resolve it when it changed.  The lookup runs in a worker thread (a
    memory-mapped MaxMind read, or ipapi.co when turned on).  Never raises."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services.geolocation_service import lookup_ip  # noqa: PLC0415

    address = seen_address(connection)
    try:
        if _needs_lookup(host, address):
            _apply(host, await asyncio.to_thread(lookup_ip, address))
    except Exception as error:  # pylint: disable=broad-exception-caught
        _lookup_failed(address, error)


def note_polled_address(host, address: Optional[str]) -> None:
    """HTTP polling path (a synchronous endpoint, already off the event
    loop): the same as ``note_seen_address`` for the poll's client address."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services.geolocation_service import lookup_ip  # noqa: PLC0415

    if host is None or address == "unknown":
        return
    try:
        if _needs_lookup(host, address):
            _apply(host, lookup_ip(address))
    except Exception as error:  # pylint: disable=broad-exception-caught
        _lookup_failed(address, error)
