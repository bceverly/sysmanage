# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Commands a host refused by its own command policy (ROADMAP 28.3).

A host owner can narrow which kinds of command the agent accepts at all
(``command_policy.allow`` in the agent's root-owned configuration file; the
server cannot change it).  The agent answers a command it does not accept
with a result whose ``result.refused`` is ``command_policy``, naming the
command's class and the classes the host accepts.

That is not a failure of the command: nothing ran.  So it is recorded as
its own kind of entry -- an audit entry on the host, ``entry_type``
``command_policy_refusal`` -- and the host page lists the recent ones
("refused by this host's command policy"), whatever the command was.  The
command's own result handling still runs, so a page that shows that
command's outcome shows the agent's refusal text too.

Every field comes from the agent and is untrusted: names are reduced to
short identifiers before they are stored.
"""

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from backend.i18n import _
from backend.services.audit_service import (
    ActionType,
    AuditService,
    EntityType,
    Result,
)

logger = logging.getLogger(__name__)

REFUSAL_CODE = "command_policy"
ENTRY_TYPE = "command_policy_refusal"
# The agent's classes (sysmanage-agent operations/command_policy.py).
KNOWN_CLASSES = frozenset(
    {"inventory", "updates", "system", "security", "scripts", "backups"}
)
WINDOW_DAYS = 7
MAX_LISTED = 20
_NAME = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")


def _name(value: Any) -> Optional[str]:
    """``value`` when it is a short lower-case identifier, else None."""
    if isinstance(value, str) and _NAME.match(value):
        return value
    return None


def _class_name(value: Any) -> str:
    name = _name(value)
    return name if name in KNOWN_CLASSES else "unclassified"


def policy_refusal(message_data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The refusal a command result reports, or None when it is not one."""
    if not isinstance(message_data, dict) or message_data.get("success") is not False:
        return None
    result = message_data.get("result")
    if not isinstance(result, dict) or result.get("refused") != REFUSAL_CODE:
        return None
    allowed = result.get("allowed_classes")
    allowed = allowed if isinstance(allowed, list) else []
    return {
        "command_type": _name(message_data.get("command_type")) or "unknown",
        "command_class": _class_name(result.get("command_class")),
        "allowed_classes": sorted(
            {name for name in allowed[:16] if _name(name) in KNOWN_CLASSES}
        ),
    }


def record_if_refused(db, connection, message_data: Dict[str, Any]) -> bool:
    """Record a refusal by policy as the host's audit entry.  Never raises:
    the result's own handling continues either way.  The caller commits."""
    refusal = policy_refusal(message_data)
    if refusal is None:
        return False
    host_id = getattr(connection, "host_id", None)
    if host_id is None:
        return False
    try:
        AuditService.log(
            db=db,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            description=_(
                "The host refused a command by its own command policy: %s "
                "(%s commands are not accepted there)"
            )
            % (refusal["command_type"], refusal["command_class"]),
            result=Result.FAILURE,
            entity_id=str(host_id),
            entity_name=getattr(connection, "hostname", None),
            details={
                "refused": REFUSAL_CODE,
                "command_id": _name_or_id(message_data.get("command_id")),
                **refusal,
            },
            entry_type=ENTRY_TYPE,
            commit=False,
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not record a command refused by a host's policy")
        return False
    logger.info(
        "Host %s refused a %s command by its own command policy",
        host_id,
        refusal["command_class"],
    )
    return True


def _name_or_id(value: Any) -> Optional[str]:
    """A command id as the agent echoed it: a UUID, else nothing."""
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def recent_refusals(db, host_id: str) -> List[Dict[str, Any]]:
    """The host's refusals by policy in the last ``WINDOW_DAYS``, newest first."""
    from backend.persistence.models import AuditLog  # noqa: PLC0415

    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        days=WINDOW_DAYS
    )
    rows = (
        db.query(AuditLog)
        .filter(
            AuditLog.entity_type == EntityType.HOST.value,
            AuditLog.entity_id == str(host_id),
            AuditLog.entry_type == ENTRY_TYPE,
            AuditLog.timestamp >= since,
        )
        .order_by(AuditLog.timestamp.desc())
        .limit(MAX_LISTED)
        .all()
    )
    listed = []
    for row in rows:
        details = row.details if isinstance(row.details, dict) else {}
        listed.append(
            {
                "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                "command_type": _name(details.get("command_type")) or "unknown",
                "command_class": _class_name(details.get("command_class")),
                "allowed_classes": [
                    name
                    for name in details.get("allowed_classes") or []
                    if _name(name) in KNOWN_CLASSES
                ],
            }
        )
    return listed
