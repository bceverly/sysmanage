# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale (ROADMAP 27.2): what follows each of its runs.

Importing this registers every recovery module's steps with
``backup_recovery`` -- the restore onto another host, the clone, the rebuild
over PXE and the drill -- and gives ``backup_results`` the runs' follow-ups
(``AFTER``) and the backup tick its pass (``tick``).
"""

from backend.services import backup_clone, backup_recovery
from backend.services import backup_drill  # noqa: F401  pylint: disable=unused-import
from backend.services import backup_pxe  # noqa: F401  pylint: disable=unused-import
from backend.services import backup_transfer

AFTER = {
    backup_clone.ACTION: backup_clone.after_clone,
    backup_transfer.GRANT_ACTION: backup_recovery.after_run,
    backup_transfer.ACTION: backup_recovery.after_run,
    backup_drill.PROBE_ACTION: backup_recovery.after_run,
}


def tick(db, now=None) -> None:
    """The backup tick's pass: due drills start, finished drills' VMs go,
    and every live recovery moves on."""
    backup_drill.tick(db, now)
    backup_recovery.tick(db, now)
    # Reads on the tenant's key host whose grant never came (28.5).
    from backend.services import (
        backup_key_host_runs,
    )  # noqa: PLC0415  pylint: disable=import-outside-toplevel

    backup_key_host_runs.expire(db)
