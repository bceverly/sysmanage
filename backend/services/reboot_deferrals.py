# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A reboot the agent deferred until a backup job finishes (2026-12-20).

An update's reboot reached macbookair eight hours into a full-read
verification and threw the pass away (production, 2026-12-19).  The agent
now holds any reboot while a backup job runs (sysmanage-agent
backup/reboot_hold) and answers ``reboot_system`` with ``deferred``: the
command did not fail and is not pending, it waits.  That answer goes into
the audit log, which is the host's command history, saying on what it
waits and until when at most; the host's page shows the live state from the
heartbeat (agent_activity.reboot_deferred).
"""

import logging
from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)

ACTOR = "system:reboot-deferral"


def record_result(db: Session, host_id: Any, message_data: Dict[str, Any]) -> bool:
    """Audit a deferred reboot; True when something was recorded."""
    result = message_data.get("result") if isinstance(message_data, dict) else None
    if not isinstance(result, dict) or result.get("deferred") is not True:
        return False
    host = (
        db.query(models.Host).filter(models.Host.id == host_id).first()
        if host_id
        else None
    )
    if host is None:
        return False
    job = (
        result.get("waiting_for") if isinstance(result.get("waiting_for"), dict) else {}
    )
    action = str(job.get("action") or "")[:32]
    deadline = str(result.get("deadline") or "")[:40]
    AuditService.log(
        db=db,
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=host.fqdn,
        description=_(
            "Reboot of %(host)s deferred: it waits for the backup job "
            "(%(job)s) running there to finish, at most until %(deadline)s"
        )
        % {"host": host.fqdn, "job": action, "deadline": deadline},
        result=Result.SUCCESS,  # it was taken: deferred, not pending or failed
        username=ACTOR,
        details={"command_id": message_data.get("command_id"), "job": action,
                 "deadline": deadline},  # fmt: skip
        commit=False,
    )
    logger.info("Reboot of %s deferred for backup job %s", host.fqdn, action)
    return True
