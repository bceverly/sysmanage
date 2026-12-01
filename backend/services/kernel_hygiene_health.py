# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a host's kernels need someone for (ROADMAP 27.8 S4, 2026-12-01).

Two facts, read by the alerting engine's ``kernel_hygiene`` condition:

* ``/boot`` filling.  Every kernel puts an image and an initramfs there, so a
  separate ``/boot`` (1-2 GB on Ubuntu) fills as old kernels pile up, and a
  full one makes the next kernel install fail half-way.  Only a SEPARATE
  ``/boot`` counts here: where ``/boot`` is a directory of ``/``, the disk
  alerts already watch ``/``.  Below the agent's update floor for ``/boot``
  (``disk_space.BOOT_FLOOR``) the agent refuses kernel updates outright.
* The boot path broken.  A cleanup that removed packages and then found a
  kept kernel's image or initramfs missing (``boot_path_broken``): the host
  may not boot.  It stays broken until a later cleanup on the host ends well.
"""

from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services.disk_space import BOOT_FLOOR

BOOT_MOUNT = "/boot"
# The cleanup's statuses that end a run; "queued" is still waiting.
_FINISHED = ("done", "failed", "refused", "unsupported", "boot_path_broken")


def boot_space(db: Session, host_id: Any) -> Optional[Dict[str, Any]]:
    """``{"mount", "percent", "free", "total", "update_refused"}`` of the
    host's separate ``/boot``, or None when it has none (or no sizes)."""
    row = (
        db.query(models.StorageDevice)
        .filter(models.StorageDevice.host_id == host_id,
                models.StorageDevice.mount_point == BOOT_MOUNT)
        .first()
    )  # fmt: skip
    if row is None:
        return None
    total = row.total_size_bytes or 0
    free = row.available_size_bytes
    if total <= 0 or free is None:
        return None
    used = row.used_size_bytes if row.used_size_bytes is not None else total - free
    return {
        "mount": BOOT_MOUNT,
        "percent": round(100.0 * used / total, 1),
        "free": int(free),
        "total": int(total),
        "update_refused": free < BOOT_FLOOR,
    }


def broken_boot_path(db: Session, host_id: Any) -> Optional[Dict[str, Any]]:
    """The host's last finished cleanup, when it left a kept kernel's boot
    files missing; None once a later one ends otherwise."""
    run = (
        db.query(models.PackageCleanupRun)
        .filter(models.PackageCleanupRun.host_id == host_id,
                models.PackageCleanupRun.mode == "apply",
                models.PackageCleanupRun.status.in_(_FINISHED))
        .order_by(models.PackageCleanupRun.created_at.desc())
        .first()
    )  # fmt: skip
    if run is None or run.status != "boot_path_broken":
        return None
    when = run.completed_at or run.created_at
    return {
        "run_id": str(run.id),
        "at": when.isoformat() if when else None,
        "missing": (run.error or "")[:500],
    }


def host_facts(db: Session, host: Any) -> Dict[str, Any]:
    """Everything the ``kernel_hygiene`` alert reads for one host."""
    return {
        "boot": boot_space(db, host.id),
        "boot_path_broken": broken_boot_path(db, host.id),
    }
