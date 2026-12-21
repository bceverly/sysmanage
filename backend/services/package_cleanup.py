# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Old kernels and unneeded packages, removed safely (ROADMAP 27.8).

The server decides what a host must keep (``kernel_boots.protected``, from
the boot history only it holds) and sends it with the command; the agent
plans with ``apt-get -s``, never removes a protected kernel, and removes
exactly an approved list.  ``plan`` shows what would go; ``apply`` removes
the approved names -- from an operator's review, or, after an automatic
update run, the agent's own fresh plan (``approve_plan``), still under the
same protections.

Every request and result is a ``package_cleanup_run``; the agent's
``package_cleanup_result`` closes the run it names, for its own host only.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import kernel_boots
from backend.services.agent_capability_service import host_supports
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

logger = logging.getLogger(__name__)
queue_ops = QueueOperations()

COMMAND = "package_cleanup"
STATUSES = ("planned", "done", "refused", "failed", "unsupported", "boot_path_broken")
_IMAGE_PREFIXES = ("linux-image-unsigned-", "linux-image-")
# What a policy may add to the command; never the run id, mode or protections.
POLICY_OPTIONS = ("never_remove", "orphans", "clean_caches")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def installed_kernels(db: Session, host) -> List[str]:
    """Every kernel release installed on the host: the agent's own list when
    it sends one, else from its ``linux-image-<release>`` packages."""
    details = host.os_details
    if isinstance(details, str):
        import json  # pylint: disable=import-outside-toplevel

        try:
            details = json.loads(details)
        except (ValueError, RecursionError):
            details = None
    if isinstance(details, dict) and isinstance(details.get("installed_kernels"), list):
        return [str(k) for k in details["installed_kernels"]]
    names = (
        db.query(models.SoftwarePackage.package_name)
        .filter(models.SoftwarePackage.host_id == host.id,
                models.SoftwarePackage.package_name.like("linux-image-%"))
        .all()
    )  # fmt: skip
    found = []
    for (name,) in names:
        release = _image_release(name or "")
        if release:
            found.append(release)
    return found


def _image_release(name: str) -> Optional[str]:
    """``6.8.0-139-generic`` from ``linux-image-[unsigned-]6.8.0-139-generic``:
    a release that starts major.minor.patch-abi.  Plain string checks, not a
    regular expression -- its ``.*`` after digits backtracked."""
    prefix = next((p for p in _IMAGE_PREFIXES if name.startswith(p)), None)
    if prefix is None:
        return None
    release = name[len(prefix) :]
    version, dash, rest = release.partition("-")
    parts = version.split(".")
    if (dash and rest[:1].isdigit() and len(parts) == 3
            and all(p.isdigit() for p in parts)):  # fmt: skip
        return release
    return None


def request(
    db: Session, host, mode: str, who: Optional[str], trigger: str = "manual",
    approved: Optional[List[str]] = None, approve_plan: bool = False,
    policy: Optional[Dict[str, Any]] = None,
) -> models.PackageCleanupRun:  # fmt: skip
    """Record a cleanup run and, unless refused, queue it to the agent.
    The caller commits.

    ``policy`` (a fleet cleanup policy's run, 27.8 S5): ``keep`` -- a
    callable that may only ADD kernels to the protections (keep-N);
    ``options`` -- ``never_remove``, ``orphans`` and ``clean_caches`` for the
    agent; ``rollout`` -- ``(rollout_id, fleet index)``."""
    now = _now()
    policy = policy or {}
    installed = installed_kernels(db, host)
    refusal, keep = kernel_boots.protected(db, host, installed)
    if not refusal and policy.get("keep"):
        keep = _only_more(keep, policy["keep"](keep, installed))
    rollout_id, stage = policy.get("rollout") or (None, None)
    run = models.PackageCleanupRun(
        host_id=host.id, mode="apply" if mode == "apply" else "plan",
        trigger=trigger, requested_by=who, protected=keep,
        approved=list(approved or []) if mode == "apply" else None,
        created_at=now, status="queued", rollout_id=rollout_id, rollout_stage=stage,
    )  # fmt: skip
    db.add(run)
    db.flush()
    if refusal:
        run.status, run.error, run.completed_at = "refused", refusal, now
        return run
    if host_supports(host, COMMAND) is False:
        run.status, run.completed_at = "unsupported", now
        run.error = "agent_cannot_clean_up"
        return run
    params: Dict[str, Any] = {
        "run_id": str(run.id), "mode": run.mode,
        "protected_releases": [k["release"] for k in keep],
    }  # fmt: skip
    if run.mode == "apply":
        params["approved"] = run.approved or []
        params["approve_plan"] = bool(approve_plan)
    options = policy.get("options") or {}
    params.update({k: options[k] for k in POLICY_OPTIONS if k in options})
    message = create_command_message(COMMAND, params)
    queue_ops.enqueue_message(
        message_type="command", message_data=message,
        direction=QueueDirection.OUTBOUND, host_id=str(host.id), db=db,
        correlation_id=str(run.id),
    )  # fmt: skip
    return run


def _only_more(keep, wanted) -> List[Dict[str, Any]]:
    """The protections, plus whatever ``wanted`` adds -- never fewer (a
    policy's keep-N can keep more kernels, never remove a protected one)."""
    have = {k["release"] for k in keep}
    extra = [dict(k) for k in wanted or []
             if isinstance(k, dict) and k.get("release") and k["release"] not in have]  # fmt: skip
    return list(keep) + extra


def _size(value) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, int(value))


def record_result(
    db: Session, host_id, data: Dict[str, Any]
) -> Optional[models.PackageCleanupRun]:
    """Close the run the agent names -- only a pending run of its own host."""
    run_id = data.get("run_id")
    if not run_id:
        return None
    run = (
        db.query(models.PackageCleanupRun)
        .filter(models.PackageCleanupRun.id == str(run_id),
                models.PackageCleanupRun.host_id == str(host_id))
        .first()
    )  # fmt: skip
    if run is None or run.status != "queued":
        return None
    status = str(data.get("status") or "failed")
    run.status = status if status in STATUSES else "failed"
    run.packages = _items(data.get("packages"))
    run.kept = _items(data.get("kept"))
    run.running_kernel = str(data.get("running_kernel") or "")[:128] or None
    run.error = str(data["error"])[:4000] if data.get("error") else None
    run.reclaimable_bytes = _size(data.get("reclaimable_bytes"))
    run.cache_bytes = _size(data.get("cache_bytes"))
    run.cache_status = str(data.get("cache_status") or "")[:24] or None
    run.completed_at = _now()
    return run


def _items(value) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:5000]:
        if isinstance(item, dict) and item.get("name"):
            entry = {"name": str(item["name"])[:255],
                     "kernel": (str(item["kernel"])[:64] if item.get("kernel") else None),
                     "reason": str(item.get("reason") or "")[:32]}  # fmt: skip
            if _size(item.get("bytes")) is not None:
                entry["bytes"] = _size(item.get("bytes"))
            out.append(entry)
    return out


def latest(db: Session, host_id, limit: int = 10) -> List[models.PackageCleanupRun]:
    runs = models.PackageCleanupRun
    return (
        db.query(runs).filter(runs.host_id == str(host_id))
        .order_by(runs.created_at.desc()).limit(limit).all()
    )  # fmt: skip


# What an apply that removed something reports as removed (a broken boot path
# is still a removal: putting the packages back is one way to mend it).
_REMOVED = ("done", "boot_path_broken")
# Not a package: the Windows component store's superseded files, which DISM
# removes for good.
COMPONENT_STORE = "windows-component-store"
# A disabled snap revision (``snap:NAME@REV``): snapd cannot install an old
# revision back by name.
SNAP_REVISION = "snap_revision"


def reinstallable(run: Optional[models.PackageCleanupRun]) -> List[str]:
    """The packages a finished apply removed that the package manager can
    put back -- the one-click reinstall (ROADMAP 27.8 S3).  An old kernel's
    packages stay in the package cache until the newer kernel is proven, so
    putting one back needs no network."""
    if run is None or run.mode != "apply" or run.status not in _REMOVED:
        return []
    return sorted({str(p["name"]) for p in run.packages or []
                   if p.get("name") and p["name"] != COMPONENT_STORE
                   and p.get("reason") != SNAP_REVISION})  # fmt: skip


def to_dict(run: models.PackageCleanupRun) -> Dict[str, Any]:
    return {
        "id": str(run.id), "mode": run.mode, "status": run.status, "trigger": run.trigger,
        "requested_by": run.requested_by, "protected": run.protected or [],
        "approved": run.approved, "packages": run.packages or [], "kept": run.kept or [],
        "running_kernel": run.running_kernel, "error": run.error,
        "reclaimable_bytes": run.reclaimable_bytes, "cache_bytes": run.cache_bytes,
        "cache_status": run.cache_status, "reinstallable": reinstallable(run),
        "rollout_id": str(run.rollout_id) if run.rollout_id else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
    }  # fmt: skip
