# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fresh compliance evidence before a Run scan.

Run scan judged the evidence the agent last sent, which can be minutes old:
beast's sshd was fixed, Run scan still failed CIS-5.2.2 on evidence from
before the fix, and the agent's next cycle sent the new setting two minutes
later (production, 2026-11-30).  So Run scan first asks the agent for its
evidence now (``collect_compliance_evidence``), waits until evidence newer
than the request arrives, then judges it.

An agent that does not advertise the command is not asked: the scan judges
what is stored, and the answer says so.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import agent_capability_service as capabilities

# How long a caller waits for the host's answer before judging what it has.
WAIT_SECONDS = 60

REASON_UNSUPPORTED = "agent_unsupported"
REASON_INACTIVE = "host_inactive"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def _row(db: Session, host_id) -> Optional[models.HostComplianceEvidence]:
    return (
        db.query(models.HostComplianceEvidence)
        .filter(models.HostComplianceEvidence.host_id == host_id)
        .first()
    )


def status(db: Session, host: models.Host) -> Dict[str, Any]:
    """When the host's stored evidence was collected and received."""
    row = _row(db, host.id)
    return {
        "host_id": str(host.id),
        "collected_at": _iso(row.collected_at if row else None),
        "received_at": _iso(row.received_at if row else None),
    }


def request(
    db: Session, host: models.Host, now: Optional[datetime] = None
) -> Dict[str, Any]:
    """Ask ``host`` for its evidence now, when its agent can be asked.  The
    caller commits, then waits for a ``received_at`` after ``requested_at``."""
    # pylint: disable=import-outside-toplevel
    from backend.services.config_mgmt_dispatch import queue_command  # noqa: PLC0415
    from backend.websocket.messages import CommandType  # noqa: PLC0415

    now = now or _now()
    answer = dict(status(db, host), requested=False, reason=None,
                  requested_at=_iso(now), wait_seconds=WAIT_SECONDS)  # fmt: skip
    if not host.active:
        answer["reason"] = REASON_INACTIVE
        return answer
    command = CommandType.COLLECT_COMPLIANCE_EVIDENCE
    # Only an agent that SAYS it has the command: an older one would answer
    # "unknown command" and the caller would wait for nothing.
    if capabilities.host_supports(host, command) is not True:
        answer["reason"] = REASON_UNSUPPORTED
        return answer
    answer["command_id"] = queue_command(db, host.id, command, {})
    answer["requested"] = True
    return answer
