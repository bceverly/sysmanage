# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Automatic Ubuntu Pro attach (2026-11-13).

The Ubuntu Pro settings page has always stored "auto-attach" beside the
master key, but nothing acted on it.  Now: when an approved host reports
Ubuntu Pro as not attached, and its tenant has auto-attach on with a
master key, the server queues one ``ubuntu_pro_attach`` with that key.

Each host is handled once, recorded in ``host.ubuntu_pro_auto_attach_at``:
the attach is never retried in a loop, and a host that has been seen
attached is marked too, so detaching it on purpose later is respected.
A failed attempt can be repeated by hand from the host's Ubuntu Pro tab.

Failed attaches (2026-12-28): the outcome of every ``ubuntu_pro_attach``
the host answers, automatic or manual, is kept on the host
(``ubuntu_pro_attach_failed_at`` / ``ubuntu_pro_attach_error``) and shown
in the host list.  A recorded failure is retried automatically, once a
day at most; a host with no recorded failure (one detached on purpose) is
still left alone.  An attach that succeeds, or a report that says Pro is
attached, clears the failure.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services.dispatch_audit import audit_sent
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

logger = logging.getLogger(__name__)

queue_ops = QueueOperations()


# A failed attach is tried again no sooner than this after it failed, and
# no sooner than this after the last automatic attempt.
RETRY_AFTER = timedelta(hours=24)

# The agent's error is kept to the column's length.
ERROR_MAX = 1000


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def clear_failure(host) -> None:
    """Forget a recorded attach failure: the host is attached now."""
    host.ubuntu_pro_attach_failed_at = None
    host.ubuntu_pro_attach_error = None


def record_failure(host, error: Optional[str]) -> None:
    """Keep a failed attach on the host until the next success clears it."""
    host.ubuntu_pro_attach_failed_at = _now()
    host.ubuntu_pro_attach_error = error


def failure_fields(host) -> Dict[str, Optional[str]]:
    """The recorded attach failure, for a host view (both None when none)."""
    failed_at = getattr(host, "ubuntu_pro_attach_failed_at", None)
    return {
        "ubuntu_pro_attach_failed_at": (
            failed_at.replace(tzinfo=timezone.utc).isoformat() if failed_at else None
        ),
        "ubuntu_pro_attach_error": (
            getattr(host, "ubuntu_pro_attach_error", None) if failed_at else None
        ),
    }


def _error_text(message_data: Dict[str, Any], result: Any) -> Optional[str]:
    """The agent's own words for a failed attach, bounded; None if it gave none."""
    text = message_data.get("error")
    if not text and isinstance(result, dict):
        text = result.get("error") or result.get("output")
    if not text:
        return None
    return str(text).strip()[:ERROR_MAX] or None


def record_result(db: Session, host_id: Any, message_data: Dict[str, Any]) -> bool:
    """An ``ubuntu_pro_attach`` answer, automatic or manual: keep a failure
    on the host, clear it on success.  The first answer, "accepted, running
    in the background", is neither and is ignored.  True when the host was
    changed; the caller commits."""
    if not host_id or not isinstance(message_data, dict):
        return False
    result = message_data.get("result")
    if isinstance(result, dict) and result.get("accepted"):
        return False
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    if host is None:
        return False
    if message_data.get("success"):
        clear_failure(host)
        logger.info("Ubuntu Pro attach succeeded on host %s", host.id)
        return True
    record_failure(host, _error_text(message_data, result))
    logger.warning("Ubuntu Pro attach failed on host %s", host.id)
    return True


def _due(host, now: datetime) -> bool:
    """Is an automatic attach due?  The first one when the host has never
    had one; after a recorded failure, one a day at most."""
    failed_at = host.ubuntu_pro_attach_failed_at
    last = host.ubuntu_pro_auto_attach_at
    if failed_at is None:
        return last is None
    if now - failed_at < RETRY_AFTER:
        return False
    return last is None or now - last >= RETRY_AFTER


def consider(db: Session, host, attached: bool) -> bool:
    """Queue an automatic attach for ``host`` if one is due.

    Called with each Ubuntu Pro report; returns True when an attach was
    queued.  Never raises into the report's handling."""
    now = _now()
    if attached:
        clear_failure(host)
        if host.ubuntu_pro_auto_attach_at is None:
            host.ubuntu_pro_auto_attach_at = now
        return False
    if not _due(host, now):
        return False
    if host.approval_status != "approved" or not host.active:
        return False
    settings = db.query(models.UbuntuProSettings).first()
    if not settings or not settings.auto_attach_enabled or not settings.master_key:
        return False
    queue_ops.enqueue_message(
        message_type="command",
        message_data=create_command_message(
            "ubuntu_pro_attach",
            {
                "token": settings.master_key,
                "organization": settings.organization_name,
            },
        ),
        direction=QueueDirection.OUTBOUND,
        host_id=host.id,
        db=db,
    )
    retry = host.ubuntu_pro_attach_failed_at is not None
    host.ubuntu_pro_auto_attach_at = now
    # 28.2: no operator acts here, so this entry (user None, the server) is
    # the only record that the server attached the host.  The key is never
    # audited.  Committed with the caller's report handling.
    audit_sent(
        db,
        None,
        f"Queued automatic Ubuntu Pro attach on host {host.fqdn}",
        entity_id=str(host.id),
        entity_name=host.fqdn,
        details={"automatic": True, "retry": retry},
        commit=False,
    )
    logger.info(
        "Ubuntu Pro auto-attach %s for host %s",
        "retry queued" if retry else "queued",
        host.id,
    )
    return True
