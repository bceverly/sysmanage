# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A cap on hosts waiting for approval (ROADMAP 28.4, Bryan 2026-12-18).

``POST /host/register`` needs no login, and a registration that carries no
credential (no enrollment token, no registration key) still adds a pending
host for an administrator to approve.  Without a cap anyone who can reach the
server could fill the approval queue (and the hosts table) with as many
pending hosts as they liked.

Once a tenant's database (the bootstrap database on a single-tenant server)
holds ``max_pending_registrations`` hosts awaiting approval, a credential-less
registration that would add another is refused: 429 with Retry-After on the
HTTP route, a refusal on the WebSocket paths, and one warning in the log per
database and window.  A registration with a valid enrollment token or
registration key is never refused here: an administrator made that
credential, with its own uses and lifetime.

Configured in ``security.max_pending_registrations`` (default 500; 0 turns
the cap off).
"""

import threading
import time
from typing import Dict, Optional

from fastapi import HTTPException

from backend.i18n import _
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.pending_cap")

DEFAULT_MAX_PENDING = 500
RETRY_AFTER_SECONDS = 600
_LOG_EVERY_SECONDS = 600.0

_lock = threading.Lock()
_last_logged: Dict[str, float] = {}


class PendingCapReached(Exception):
    """A credential-less registration would pass the pending-host cap."""


def max_pending() -> int:
    """The configured cap; 0 means no cap."""
    from backend.config import config  # pylint: disable=import-outside-toplevel

    try:
        security = config.get_config().get("security") or {}
    except Exception:  # pylint: disable=broad-exception-caught
        security = {}
    value = security.get("max_pending_registrations", DEFAULT_MAX_PENDING)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return DEFAULT_MAX_PENDING
    return value


def _pending_count(session) -> int:
    from backend.persistence import models  # pylint: disable=import-outside-toplevel

    return (
        session.query(models.Host)
        .filter(models.Host.approval_status == "pending")
        .count()
    )


def _log_once(label: str, count: int, cap: int, now: float) -> None:
    with _lock:
        last = _last_logged.get(label)
        if last is not None and now - last < _LOG_EVERY_SECONDS:
            return
        _last_logged[label] = now
    logger.warning(
        "Registration refused: %d hosts already wait for approval in %s "
        "(security.max_pending_registrations = %d). Approve or delete pending "
        "hosts, or raise the cap.",
        count,
        label,
        cap,
    )


def over_cap(session, label: str = "bootstrap", now: Optional[float] = None) -> bool:
    """Whether a credential-less registration into ``session``'s database
    would pass the cap (logged once per database and window)."""
    cap = max_pending()
    if cap == 0:
        return False
    count = _pending_count(session)
    if count < cap:
        return False
    _log_once(label, count, cap, time.monotonic() if now is None else now)
    return True


def check(session, label: str = "bootstrap") -> None:
    """Raise PendingCapReached when ``over_cap``."""
    if over_cap(session, label):
        raise PendingCapReached(label)


def http_refusal() -> HTTPException:
    """The HTTP answer to a registration over the cap."""
    return HTTPException(
        status_code=429,
        detail=_(
            "Too many hosts are waiting for approval. Try again later, or ask "
            "an administrator to approve or remove pending hosts."
        ),
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


def reset_for_tests() -> None:
    with _lock:
        _last_logged.clear()
