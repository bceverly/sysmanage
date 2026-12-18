# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which host a command was sent to, from the feature row that sent it
(ROADMAP 28.5).

The outbound queue row names the host a command went to, and
``inbound_identity.command_owner`` reads it.  That row is purged after a
week, but the feature rows that recorded the command id stay: a backup run,
a clock resync, an NTP policy apply, a smartmontools or antivirus deploy...
Their recorders find the row by command id alone, so once the queue row was
gone any host could answer another host's command.  This module is the
fallback: every feature row that keeps a command id also names the host the
command went to, and that is the command's owner.

A new feature that records a command id and closes its row from a
command_result belongs in ``_RECORDS``.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# (model name in backend.persistence.models, command id column, host column:
# the host the command was sent to).
_RECORDS = (
    ("ClockResync", "command_id", "host_id"),
    ("NtpPolicyState", "command_id", "host_id"),
    ("HardwareToolInstall", "command_id", "host_id"),
    ("AntivirusAutoDeploy", "command_id", "host_id"),  # deploy and ensure_swap
    ("BackupRun", "command_id", "host_id"),  # the backed-up or storage host
    ("BackupRepositoryScan", "command_id", "storage_host_id"),
    ("BackupGoneRepository", "removal_command_id", "storage_host_id"),
    ("BackupEquip", "command_id", "host_id"),
    ("BackupReach", "command_id", "host_id"),
    ("BackupOffsiteRun", "command_id", "host_id"),
    ("CloudBackupRun", "command_id", "host_id"),
    ("ConfigJobTarget", "command_id", "host_id"),
    ("AutoUpdateRun", "command_id", "host_id"),
    ("AdvisorProposal", "command_id", "host_id"),
    ("NetworkDiscoveryDispatch", "command_id", "host_id"),
    ("NetworkSweepRun", "command_id", "agent_host_id"),
)


class LookupFailed(Exception):
    """The feature rows could not be read; the caller must refuse."""


def _owner_in(db, model, command_column, host_column, command_id) -> Optional[str]:
    row = (
        db.query(getattr(model, host_column))
        .filter(getattr(model, command_column) == command_id)
        .first()
    )
    if row is None or row[0] is None:
        return None
    return str(row[0])


def recorded_owner(db, command_id: Any) -> Optional[str]:
    """The host the feature row recording ``command_id`` names, or None when
    no feature row records it.  Raises LookupFailed when the rows cannot be
    read (logged here, with the command id)."""
    if not command_id or not isinstance(command_id, str) or len(command_id) > 64:
        return None
    from backend.persistence import models  # noqa: PLC0415

    try:
        with db.begin_nested():
            for name, command_column, host_column in _RECORDS:
                model = getattr(models, name)
                owner = _owner_in(db, model, command_column, host_column, command_id)
                if owner is not None:
                    return owner
    except Exception as exc:  # pylint: disable=broad-except
        logger.error(
            "Could not read which host command %s was sent to; the result "
            "is refused",
            command_id,
            exc_info=True,
        )
        raise LookupFailed(command_id) from exc
    return None
