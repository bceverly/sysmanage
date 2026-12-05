# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which restate and restate-proxy each host runs (2026-12-04).

The server learned restate's version only from a backup run or a configure
reply, and restate-proxy's never: after an upgrade the Backups pages showed
the old version until the next run, or until the host was reconfigured.  The
agent now reports both (``backup_tools``) on every heartbeat and on Request
Host Data.  A report records them on the host and on its policies -- as the
host backed up, and as the storage host of a target -- and a restate that
CHANGED re-sends the job files, as a run reporting a new version does.
"""

import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

MAX_LENGTH = 64


def note_version(
    policy: models.BackupPolicy, field: str, version: Optional[str]
) -> None:
    """Record which restate ran; when it CHANGED, re-send the job files.

    The agent writes job files for the restate it found at configure time --
    a key such as ``create`` only when that restate lists it.  A restate
    upgraded in place keeps those old job files until something re-sends
    them (lab, 2026-10-20: 2.0.0.1 -> 2.0.0.4 never got ``create``), so a
    new version bumps ``config_version`` and the scheduler re-configures.
    """
    if not version:
        return
    known = getattr(policy, field)
    if known and known != version:
        policy.config_version += 1
        logger.info(
            "Backup policy %s: restate changed %s -> %s; re-sending job files",
            policy.id,
            sanitize_log(known),  # the agent reported both: no forged lines
            sanitize_log(version),
        )
    setattr(policy, field, version)


def _clean(value: Any) -> Optional[str]:
    return str(value)[:MAX_LENGTH] if isinstance(value, str) and value else None


def _storage_policies(db: Session, host: models.Host):
    """The policies whose repository is on a target ``host`` serves."""
    served = db.query(models.BackupTarget.id).filter(
        models.BackupTarget.storage_host_id == host.id
    )
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.target_id.in_(served.scalar_subquery()))
        .all()
    )


def note_reported(
    db: Session, host: models.Host, tools: Optional[Dict[str, Any]]
) -> bool:
    """Record an agent's ``backup_tools`` report; True when anything changed.

    ``None`` (an older agent, which does not report) changes nothing; a
    report without restate clears the host's version -- it was removed."""
    if not isinstance(tools, dict):
        return False
    restate = _clean(tools.get("restate"))
    proxy = _clean(tools.get("restate_proxy"))
    if host.restate_version == restate and host.restate_proxy_version == proxy:
        return False
    host.restate_version = restate
    host.restate_proxy_version = proxy
    if restate:
        for policy in db.query(models.BackupPolicy).filter(
            models.BackupPolicy.host_id == host.id
        ):
            note_version(policy, "restate_version", restate)
        for policy in _storage_policies(db, host):
            note_version(policy, "storage_restate_version", restate)
    return True
