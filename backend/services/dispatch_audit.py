# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One audit entry for a command an operator (or the server) sent to hosts.

ROADMAP 28.2 found routes that queue code, packages or trust onto hosts and
wrote no audit entry at all: the unheld /fleet routes, drift remediation,
finding repair, advisor approval, unheld config job launches, Ubuntu Pro
attach, enroll and auto-attach, child-host distribution edits.  They all
write the same shape of entry, so the shape lives here once.

The entry is an EXECUTE on the host (or hosts) the command went to.  It
records WHAT was sent by name, never a body: a profile, a shell command's
environment or a token can carry secrets, and the audit log is readable by
more people than the thing that was sent.

Writing the entry never raises.  The command is already queued when this
runs; an audit failure must not turn a sent command into a 500 the operator
retries (which would send it twice).  The failure is logged loudly instead.
"""

import logging
from typing import Any, Dict, Optional

from backend.services.audit_service import ActionType, AuditService, EntityType

logger = logging.getLogger(__name__)


def audit_sent(  # pylint: disable=too-many-arguments
    db,
    user,
    description: str,
    *,
    entity_type: EntityType = EntityType.HOST,
    entity_id: Optional[str] = None,
    entity_name: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    action_type: ActionType = ActionType.EXECUTE,
    commit: bool = True,
) -> None:
    """Record that ``user`` (None for the server itself) sent something.

    ``commit=False`` only adds the entry to ``db``, for a caller that commits
    its own transaction afterwards (the agent-message handlers)."""
    try:
        AuditService.log(
            db=db,
            action_type=action_type,
            entity_type=entity_type,
            description=description,
            user_id=getattr(user, "id", None),
            username=getattr(user, "userid", None),
            entity_id=entity_id,
            entity_name=entity_name,
            details=details or {},
            commit=commit,
        )
    except Exception:  # pylint: disable=broad-except
        # Identifiers only: the description can carry user-supplied text.
        logger.exception(
            "Could not write the audit entry (%s %s)", action_type, entity_type
        )
        if not commit:
            return  # the caller's transaction is not ours to roll back
        try:
            db.rollback()
        except Exception:  # pylint: disable=broad-except
            logger.debug("Rollback after a failed audit write also failed")
