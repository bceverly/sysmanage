# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What one agent's message may touch (ROADMAP 28.5).

THREAT
------
One managed host is fully compromised: its agent sends anything it likes over
its own authenticated connection.  Its identity is the host it proved at the
handshake (WebSocket SYSTEM_INFO) or by its host token (HTTP poll) -- never a
host id, host name, command id or record id that the message body carries.

RULES
-----
* A message speaks only for its own host.  A body ``host_id`` naming another
  host is refused (``claims_other_host``), on every transport.
* A command result answers only a command sent to that host
  (``command_for_other_host``): the command id is the outbound queue row's id,
  and that row names the host it was sent to -- or, once the row is purged,
  the feature row that recorded the command id does (``command_records``).
* A host name or address the agent reports is stored only when it is a plain
  name or address (``clean_hostname`` / ``clean_ip``): host names travel on to
  other hosts' commands, other systems and the UI.

Every refusal is logged with its host and reason -- rate limited per host and
reason, so a host sending a flood of bad messages cannot flood the log, and
never silently (the count of suppressed lines is reported with the next one).
"""

import ipaddress
import re
import threading
import time
import uuid
from typing import Any, Dict, Optional, Tuple

from backend.utils.verbosity_logger import get_logger, sanitize_log

logger = get_logger(__name__)

# RFC 1123 host names, plus the underscore some platforms put in them.  The
# first character is a letter or digit, so a name can never read as an
# option ("-x") on any command line it reaches.
MAX_HOSTNAME_LENGTH = 253
_HOSTNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\Z")

LOG_EVERY_SECONDS = 60.0
_MAX_TRACKED = 4096  # (reason, host) pairs remembered for rate limiting

_log_lock = threading.Lock()
_last_logged: Dict[Tuple[str, str], Tuple[float, int]] = {}


def _uuid(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        return None


def same_host(first: Any, second: Any) -> bool:
    """Whether two host ids name the same host (str or UUID, any case)."""
    left, right = _uuid(first), _uuid(second)
    if left is None or right is None:
        return str(first) == str(second)
    return left == right


def clean_hostname(value: Any) -> Optional[str]:
    """``value`` when it is a plain host name, else None."""
    if not isinstance(value, str):
        return None
    if not value or len(value) > MAX_HOSTNAME_LENGTH:
        return None
    return value if _HOSTNAME.match(value) else None


def clean_ip(value: Any) -> Optional[str]:
    """``value`` when it is an IPv4 or IPv6 address, else None."""
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return None
    return value


def claims_other_host(message_data: Any, host_id: Any) -> Optional[str]:
    """The other host a message's body claims to speak for, or None."""
    if not isinstance(message_data, dict) or host_id is None:
        return None
    claimed = message_data.get("host_id")
    if not claimed or same_host(claimed, host_id):
        return None
    return str(claimed)


def command_owner(db, command_id: Any) -> Optional[str]:
    """The host an outbound command was sent to, or None when no such
    command is on record.

    The outbound queue row says, while it is kept; once it is purged, the
    feature row that recorded the command id says (``command_records``).
    Raises ``command_records.LookupFailed`` when that cannot be read."""
    if not command_id or not isinstance(command_id, str) or len(command_id) > 64:
        return None
    from backend.persistence.models import MessageQueue  # noqa: PLC0415
    from backend.websocket.queue_enums import QueueDirection  # noqa: PLC0415

    row = (
        db.query(MessageQueue.host_id)
        .filter(
            MessageQueue.message_id == command_id,
            MessageQueue.direction == QueueDirection.OUTBOUND,
            MessageQueue.host_id.is_not(None),
        )
        .first()
    )
    if row is not None:
        return str(row[0])
    from backend.websocket import command_records  # noqa: PLC0415

    return command_records.recorded_owner(db, command_id)


def command_for_other_host(db, command_id: Any, host_id: Any) -> Optional[str]:
    """The other host ``command_id`` was sent to, or None when it was sent
    to ``host_id`` (or is not on record).  When the owner cannot be read the
    answer is "another host": fail closed."""
    from backend.websocket import command_records  # noqa: PLC0415

    try:
        owner = command_owner(db, command_id)
    except command_records.LookupFailed:
        return "unknown (lookup failed)"
    if owner is None or same_host(owner, host_id):
        return None
    return owner


def _suppressed_since_last(reason: str, host_id: Any) -> Optional[int]:
    """How many like reports were held back since the last one, or None when
    this one is held back too (rate limit per reason and host)."""
    key = (str(reason), str(host_id))
    now = time.monotonic()
    with _log_lock:
        last, suppressed = _last_logged.get(key, (None, 0))
        if last is not None and now - last < LOG_EVERY_SECONDS:
            _last_logged[key] = (last, suppressed + 1)
            return None
        if len(_last_logged) >= _MAX_TRACKED:
            _last_logged.clear()
        _last_logged[key] = (now, 0)
    return suppressed


def trimmed(reason: str, message_type: Any, host_id: Any, detail: Any = None) -> None:
    """Log an inbound message that was cut down to its bounds (and then
    handled): loud, with context, rate limited like ``refuse``."""
    suppressed = _suppressed_since_last("trimmed: " + reason, host_id)
    if suppressed is None:
        return
    logger.warning(
        "Trimmed %s message from host %s: %s (%s); %d similar message(s) "
        "since the last report",
        sanitize_log(str(message_type)),
        sanitize_log(str(host_id)),
        reason,
        sanitize_log(str(detail)) if detail is not None else "-",
        suppressed,
    )


def refuse(reason: str, message_type: Any, host_id: Any, detail: Any = None) -> None:
    """Log a refused inbound message: loud, with context, rate limited."""
    suppressed = _suppressed_since_last(reason, host_id)
    if suppressed is None:
        return
    logger.warning(
        "Refused %s message from host %s: %s (%s); %d similar refusal(s) "
        "since the last report",
        sanitize_log(str(message_type)),
        sanitize_log(str(host_id)),
        reason,
        sanitize_log(str(detail)) if detail is not None else "-",
        suppressed,
    )


def reset_log_limits() -> None:
    """Forget the rate limits (tests)."""
    with _log_lock:
        _last_logged.clear()
