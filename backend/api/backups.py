# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Fleet backup with restate (ROADMAP Phase 24, Community scope).

``GET /backups/overview`` -- the target, every approved host's backup
status (``ok``, ``incomplete``, ``overdue``, ``failed``, ``never``,
``not_equipped`` with its reason, ...), coverage, next due, and the restate
versions in use; the target carries its storage side's status and
warnings (``backend.services.backup_storage_status``).  ``GET
/backups/summary`` -- counts, for the dashboard (a target whose storage side
is broken counts once).

``POST /backups/targets``, ``PUT``/``DELETE /backups/targets/{id}`` -- the
one target (Community: a second is 409).  Manage Backups.

``GET /host/{id}/backup`` -- one host's status, policy and snapshots.
``PUT``/``DELETE /host/{id}/backup-policy`` -- its schedule, retention,
check cadence and quiesce.  ``POST /host/{id}/backup-now`` -- a capture now
(or ``estimate``/``snapshots`` on the host, ``check`` on the storage host).  Manage Backups.

``GET /backups/runs`` (``?host_id``, ``limit``, ``offset``), ``GET
/backups/runs/{id}`` and ``GET /host/{id}/backup-snapshots``.

``POST /host/{id}/backup-restore`` -- Restore Files.  Into the agent's
staging directory, or with ``in_place`` over the host's own files (specific
paths only, acknowledged with ``acknowledge_in_place``; the agent picks the
root and spares its own state); ``dry_run`` (the default) only previews.
Snapshots are not signed in Community, so the request must acknowledge that
explicitly (``acknowledge_unsigned``).

Every change is audited.
"""

import json
import re
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api import backups_retention as retention
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import N_, _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_escrow
from backend.services import backup_server
from backend.api import backups_restore_flow as restore_flow
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_job_files as job_files
from backend.services import backup_jobs as jobs
from backend.services import backup_quota
from backend.services import backup_moves as moves
from backend.services import backup_offsite_coverage as offsite_coverage
from backend.services import backup_package_restore as package_restore
from backend.services import backup_gone
from backend.services import backup_proxy
from backend.services import backup_reach as reach
from backend.services import backup_targets as targets
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tick
from backend.services import backup_views as views
from backend.services.audit_service import ActionType, AuditService, EntityType
from backend.services.backup_server import SERVER_HOST

router = APIRouter(dependencies=[Depends(JWTBearer())])

_HOOK_NAME = re.compile(r"^[a-z0-9_-]{1,32}\Z")
_SNAPSHOT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,254}\Z")
_RUNNABLE = {
    "capture": "host",
    "estimate": "host",
    "snapshots": "host",
    "check": "storage",
    "repack": "storage",
    "prepare": "storage",
}


class PolicyBody(BaseModel):
    enabled: bool = True
    interval_hours: int = 24
    window_start_hour: Optional[int] = None
    # A month of daily backups when a caller gives no count (2026-10-29).
    keep_last: int = 30
    # Grandfather-father-son (Pro+ to set): 0 = not used.
    keep_daily: int = 0
    keep_weekly: int = 0
    keep_monthly: int = 0
    keep_yearly: int = 0
    # Pro+ scheduled verification: a full-read check every N days (0 = off);
    # None keeps a policy's own, and gives a new one the default (on with
    # the Pro+ engine: retention.DEFAULT_VERIFY_DAYS).
    verify_interval_days: Optional[int] = None
    check_interval_days: int = 7
    quiesce: bool = False
    quiesce_with: List[str] = Field(default_factory=list)
    keep_paths: List[str] = Field(default_factory=list)
    skip_paths: List[str] = Field(default_factory=list)
    # Its target (27.3, Enterprise for any but the default); None keeps the
    # one it has, or gives a new policy the default.
    target_id: Optional[str] = None


class RunBody(BaseModel):
    action: str = "capture"


MAX_BULK_HOSTS = 500


class BulkBackupBody(BaseModel):
    host_ids: List[str] = Field(min_length=1, max_length=MAX_BULK_HOSTS)


class RestoreBody(BaseModel):
    snapshot: str = Field(min_length=1, max_length=255)
    include: List[str] = Field(default_factory=list)
    exclude: List[str] = Field(default_factory=list)
    dry_run: bool = True
    acknowledge_unsigned: bool = False
    # Over the host's own files rather than into staging (24.9).
    in_place: bool = False
    acknowledge_in_place: bool = False
    # The snapshot's packages put back first (Pro+ 24.6; in place only).
    packages: bool = False
    acknowledge_packages: bool = False
    # From the host's off-site copy (27.3): through that target's proxy, so
    # it works while this site's storage is down.  In every edition.
    offsite: bool = False


def _bad(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail=message)


def _require(current_user, role: SecurityRoles) -> None:
    if not current_user.has_role(role):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required") % role.value,
        )


def _uuid_or_404(value: str, message: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=message) from exc


def _host_or_404(db: Session, host_id: str) -> models.Host:
    key = _uuid_or_404(host_id, _("Host not found"))
    host = db.query(models.Host).filter(models.Host.id == key).first()
    if host is None:
        raise HTTPException(status_code=404, detail=_("Host not found"))
    return host


def _host_or_none(db: Session, host_id: str) -> Optional[models.Host]:
    try:
        key = uuid.UUID(str(host_id))
    except ValueError:
        return None
    return db.query(models.Host).filter(models.Host.id == key).first()


def _absolute_path(value: Optional[str], label: str) -> None:
    if value is None:
        return
    if not value.startswith("/") or ".." in value.split("/") or "\x00" in value:
        raise _bad(_("%s must be an absolute path without '..'") % label)


def _in_range(value: Optional[int], low: int, high: int, label: str) -> None:
    if value is not None and not low <= value <= high:
        raise _bad(_("%s is out of range") % label + f" ({low}-{high})")


def _validate_policy(body: PolicyBody) -> None:
    _in_range(body.interval_hours, 1, 720, _("Interval (hours)"))
    _in_range(body.window_start_hour, 0, 23, _("Window start hour"))
    _in_range(body.keep_last, 1, 1000, _("Snapshots to keep"))
    _in_range(body.check_interval_days, 1, 90, _("Check interval (days)"))
    if len(body.quiesce_with) > 10 or not all(
        _HOOK_NAME.match(n) for n in body.quiesce_with
    ):
        raise _bad(_("Quiesce hooks must be up to 10 short lowercase names"))
    _validate_path_rules(body.keep_paths + body.skip_paths)


# Each pattern becomes one line of a restate rules file on the host (the
# agent checks again): no control characters, no leading or trailing space,
# no comment marker.
MAX_PATH_RULES = 50
MAX_PATH_RULE = 512


def _validate_path_rules(patterns: List[str]) -> None:
    if len(patterns) > MAX_PATH_RULES:
        raise _bad(_("At most 50 path rules can be set"))
    for pattern in patterns:
        if (
            not pattern
            or len(pattern) > MAX_PATH_RULE
            or pattern != pattern.strip()
            or pattern.startswith("#")
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in pattern)
        ):
            raise _bad(
                _(
                    "Each path rule is one line of up to 512 characters, "
                    "without leading or trailing spaces or a leading #"
                )
            )


def _validate_restore(body: RestoreBody) -> None:
    if not _SNAPSHOT_NAME.match(body.snapshot):
        raise _bad(_("The snapshot name is not valid"))
    if len(body.include) > 50 or len(body.exclude) > 50:
        raise _bad(_("At most 50 paths can be restored at once"))
    for pattern in body.include + body.exclude:
        if not pattern or len(pattern) > 1024 or "\x00" in pattern:
            raise _bad(_("A restore path is empty or too long"))
        if ".." in pattern.split("/"):
            raise _bad(_("A restore path must not contain '..'"))
        if not pattern.startswith(("/", "**/")):
            # restate matches paths as a rules file writes them; "~" or a
            # relative path matches nothing, so a preview would "succeed"
            # with no files (lab 2026-10-25).
            raise _bad(
                _("A restore path must be absolute, such as /home/alice/notes.txt")
            )
    if body.in_place:
        _validate_in_place(body)


_WILDCARDS = set("*?[")


def _validate_in_place(body: RestoreBody) -> None:
    """The agent's own rule (job_builder._in_place_includes), said early:
    name what is replaced -- never the whole host, which is a rebuild."""
    if not body.include:
        raise _bad(
            _("Name the paths to put back; a whole host is not restored in place")
        )
    for pattern in body.include:
        first = pattern.lstrip("/").split("/", 1)[0]
        if not pattern.startswith("/") or not first or _WILDCARDS & set(first):
            raise _bad(
                _("Each path restored in place must be specific, such as /etc/nginx")
            )
    if not body.dry_run and not body.acknowledge_in_place:
        raise HTTPException(
            status_code=409,
            detail=_("Confirm that the host's files at these paths will be replaced"),
        )


def _audit(db, current_user, entity_type, entity_id, name, description, details):
    AuditService.log(
        db=db,
        user_id=current_user.id,
        username=current_user.userid,
        action_type=ActionType.UPDATE,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else None,
        entity_name=name,
        description=description,
        details=details,
        commit=False,
    )


# --- overview -------------------------------------------------------------


@router.get("/backups/overview")
def backups_overview(db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    return views.overview(db)


@router.get("/backups/summary")
def backups_summary(db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    data = views.overview(db)
    return {
        "configured": data["target"] is not None,
        "counts": data["counts"],
        "attention": views.attention_count(data),
        "target_problem": views.target_problem(data),
        "total": sum(1 for row in data["hosts"] if row["policy"]),
        "escrow_stale": backup_escrow.status(db)["stale"],  # Pro+ break-glass
        "server_unprotected": bool(data["server"]["warn"]),  # 25.9
    }


# --- per host -------------------------------------------------------------


def _policy_of(db: Session, host: models.Host) -> Optional[models.BackupPolicy]:
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )


def _snapshots(db: Session, host: models.Host, include_gone: bool = False):
    query = db.query(models.BackupSnapshot).filter(
        models.BackupSnapshot.host_id == host.id
    )
    if not include_gone:
        query = query.filter(models.BackupSnapshot.gone_at.is_(None))
    return query.order_by(models.BackupSnapshot.created_at.desc()).all()


@router.get("/host/{host_id}/backup")
def host_backup(host_id: str, db: Session = Depends(get_tenant_db)):
    host = _host_or_404(db, host_id)
    view = views.host_status(db, host)
    target = jobs.host_target(db, host)  # its own, or where it would go
    view["target"] = views.target_dict(target, db) if target else None
    # A storage host: is anything it keeps backed up nowhere? (2026-12-20)
    view["offsite_coverage"] = offsite_coverage.for_storage_host(db, host)
    return view


@router.get("/host/{host_id}/backup-snapshots")
def host_snapshots(
    host_id: str,
    include_gone: bool = False,
    db: Session = Depends(get_tenant_db),
) -> List[Dict[str, Any]]:
    host = _host_or_404(db, host_id)
    return [views.snapshot_dict(s) for s in _snapshots(db, host, include_gone)]


def _apply_policy(policy: models.BackupPolicy, body: PolicyBody) -> None:
    policy.enabled = body.enabled
    policy.interval_hours = body.interval_hours
    policy.window_start_hour = body.window_start_hour
    policy.keep_last = body.keep_last
    policy.check_interval_days = body.check_interval_days
    policy.quiesce = body.quiesce
    policy.quiesce_with = json.dumps(list(body.quiesce_with))
    policy.keep_paths = json.dumps(list(body.keep_paths))
    policy.skip_paths = json.dumps(list(body.skip_paths))
    policy.updated_at = jobs.now()


@router.put("/host/{host_id}/backup-policy")
def put_policy(
    host_id: str,
    body: PolicyBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, host_id)
    if backup_server.server_host_id(db) == str(host.id):
        raise HTTPException(status_code=409, detail=_(SERVER_HOST))
    return save_policy(db, current_user, host, body)


def save_policy(db, current_user, host, body: PolicyBody, mark=None) -> Dict[str, Any]:
    """Create or change ``host``'s policy; ``mark(policy)`` runs before the
    configure job goes out (the server's own policy, 25.9)."""
    _validate_policy(body)
    policy = _policy_of(db, host)
    # Its target: the one named, else the one it has, else the default (27.3).
    target = targets.chosen(db, body.target_id, jobs.target_of(db, policy))
    backup_quota.refuse_below_floor(db, target, body.keep_last)  # the plan's (27.4)
    # A host with backups elsewhere moves by copy, then switch: its policy
    # stays on its target until the copy is checked (27.3).
    move = moves.plan(db, policy, host, target, current_user.userid)
    reach.refuse_if_blocked(db, host)
    gfs = retention.check_gfs_change(  # 402 to change without Pro+
        policy, body, jobs.target_storage_abilities(db, target.id)
    )
    if policy is None:
        policy = models.BackupPolicy(
            host_id=host.id,
            target_id=target.id,
            config_version=1,
            host_acked_version=0,
            storage_acked_version=0,
            created_at=jobs.now(),
            created_by=current_user.userid,
        )
        db.add(policy)
    else:
        policy.config_version += 1
        if move is None:
            policy.target_id = target.id
    _apply_policy(policy, body)
    retention.apply_gfs(policy, gfs)
    policy.tag_policy_id = None  # Configure makes it this host's own (24.6)
    if mark is not None:
        mark(policy)
    _audit(
        db,
        current_user,
        EntityType.HOST,
        host.id,
        host.fqdn,
        "Backup policy set",
        body.model_dump() | {"target": target.name, "moving": move is not None},
    )
    backup_tick.configure_now(db)  # take effect now, not on the next tick
    reach.start(db, host)  # when due
    db.commit()
    return views.policy_dict(policy)


@router.delete("/host/{host_id}/backup-policy")
def delete_policy(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Stops scheduling; the repository and its snapshots are left alone --
    and, on the operator's pool, keep counting against the quota until the
    storage no longer holds them (27.4).  Their record is kept as backups of
    a host that is gone (28.24), to be removed safely later."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, host_id)
    policy = _policy_of(db, host)
    if policy is None:
        raise HTTPException(status_code=404, detail=_("No backup policy"))
    backup_gone.retain_policy(db, policy, host, backup_gone.POLICY, current_user.userid)
    _audit(
        db,
        current_user,
        EntityType.HOST,
        host.id,
        host.fqdn,
        "Backup policy removed",
        {},
    )
    db.delete(policy)
    db.commit()
    return {"deleted": True}


def nfs_retired_message() -> str:
    """Why nothing is sent for a host whose target is still on NFS (28.10)."""
    return _(
        "This host's backup target still uses NFS, which SysManage no longer "
        "supports for backups. Switch the target to restate-proxy."
    )


def _ready_policy(
    db: Session, host: models.Host, host_ack: bool = True
) -> models.BackupPolicy:
    """The host's policy, refused (409) until the host can run backups and,
    unless ``host_ack`` is False, has accepted its job files."""
    ready, reason = jobs.equipped(host)
    if not ready:
        raise HTTPException(
            status_code=409,
            detail=_("This host cannot run backups yet (%s)") % reason,
        )
    policy = _policy_of(db, host)
    if policy is not None and backup_proxy.nfs_retired(jobs.target_of(db, policy)):
        raise HTTPException(status_code=409, detail=nfs_retired_message())
    if policy is not None and backup_proxy.proxy_pending(jobs.target_of(db, policy)):
        raise HTTPException(
            status_code=409,
            detail=_("This host's backup target is on restate-proxy, which is not "
                     "set up yet: choose the storage host that runs restate-proxy"),
        )  # fmt: skip
    if policy is None or (host_ack and policy.host_acked_version < 1):
        raise HTTPException(
            status_code=409,
            detail=_("This host's backup is not configured yet"),
        )
    return policy


def _run_host(db: Session, policy, host: models.Host, action: str):
    if _RUNNABLE[action] == "host":
        return host.id
    target = jobs.target_of(db, policy)
    storage = jobs.storage_host(db, target)
    if (
        storage is None
        or not jobs.equipped(storage)[0]
        or not (policy.storage_acked_version)
    ):
        raise HTTPException(
            status_code=409,
            detail=_("The backup storage host is not ready"),
        )
    return storage.id


def _capture_waits(
    db: Session, current_user, host, policy, reason: str
) -> Dict[str, Any]:
    """Back up now that cannot start yet (27.4): a pool host's first backup
    being encrypted, or job files the host (or the storage host) has not
    accepted, or a new repository not yet prepared.  Recorded as a request,
    which the scheduler starts once they are there -- a capture with older
    job files can write into the wrong repository, in the clear."""
    policy.capture_requested_at = policy.capture_requested_at or jobs.now()
    backup_tick.configure_now(db)  # the job files go out now
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup capture requested", {"waiting": reason})  # fmt: skip
    db.commit()
    return {"id": None, "policy_id": str(policy.id), "host_id": str(host.id),
            "action": "capture", "status": "waiting", "reason": reason}  # fmt: skip


def _capture_wait_reason(db: Session, policy, host, action: str) -> Optional[str]:
    """Why a "Back up now" capture is recorded as a request, or None."""
    if action != "capture" or jobs.pending(db, policy.id, action):
        return None
    if backup_quota.encrypt_first(db, policy, host):
        return "encrypt_first"
    return job_files.capture_hold(db, policy)


@router.post("/host/{host_id}/backup-now")
def backup_now(
    host_id: str,
    body: Optional[RunBody] = None,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    action = (body or RunBody()).action
    if action not in _RUNNABLE:
        raise _bad(_("Unknown backup action"))
    host = _host_or_404(db, host_id)
    # Prepare runs on the storage host and needs only the storage side's job
    # files (_run_host checks those): a new host's own configure is refused
    # until its export exists, which is what Prepare makes.
    policy = _ready_policy(db, host, host_ack=action != jobs.PREPARE)
    if _RUNNABLE[action] == "host":
        reach.refuse_if_blocked(db, host)
    if action == "capture":  # over the pool's quota past its grace (27.4)
        backup_quota.refuse_capture(db, policy)
    waiting = _capture_wait_reason(db, policy, host, action)
    if waiting is not None:
        return _capture_waits(db, current_user, host, policy, waiting)
    if action == "repack" and jobs.encrypted(policy):
        # Rewriting packs needs the secret key, which the storage host never
        # holds (Pro+ backup_engine: it stays keyless).
        raise HTTPException(
            status_code=409,
            detail=_("An encrypted repository cannot be repacked on the storage host"),
        )
    if jobs.pending(db, policy.id, action):
        raise HTTPException(
            status_code=409, detail=_("That backup job is already queued or running")
        )
    run = jobs.queue_run(
        db, policy, _run_host(db, policy, host, action), action, current_user.userid
    )
    _audit(
        db,
        current_user,
        EntityType.HOST,
        host.id,
        host.fqdn,
        f"Backup {action} requested",
        {"run_id": str(run.id)},
    )
    db.commit()
    return views.run_dict(run)


def _bulk_skip_reason(db: Session, host: Optional[models.Host]) -> Optional[str]:
    """Why a host cannot take a "Back up now" from the bulk action, or None."""
    if host is None:
        return "no_host"
    ready, reason = jobs.equipped(host)
    if not ready:
        return reason or "not_equipped"
    policy = _policy_of(db, host)
    if policy is None:
        return "no_policy"
    if backup_proxy.nfs_retired(jobs.target_of(db, policy)):
        return backup_proxy.NFS_RETIRED
    if policy.host_acked_version < 1:
        return "not_configured"
    if jobs.pending(db, policy.id, "capture"):
        return "running"
    if backup_quota.captures_blocked(db, policy):
        return "over_quota"
    return reach.UNREACHABLE if reach.blocked(db, host) else None


@router.post("/backups/backup-now")
def bulk_backup_now(
    body: BulkBackupBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """ "Back up now" for many hosts.  Each ready host's request starts as
    soon as the target has a free slot under its concurrency cap -- at once
    for the first ones, and as running captures finish for the rest -- so a
    fleet-wide click never floods the storage host.  A host that cannot run
    a capture is skipped, with the reason."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    requested, skipped = 0, []
    now = jobs.now()
    for host_id in dict.fromkeys(body.host_ids):  # de-duplicated, in order
        host = _host_or_none(db, host_id)
        reason = _bulk_skip_reason(db, host)
        if reason is not None:
            skipped.append(
                {"host_id": host_id, "fqdn": host.fqdn if host else None,
                 "reason": reason}
            )  # fmt: skip
            continue
        policy = _policy_of(db, host)
        policy.capture_requested_at = policy.capture_requested_at or now
        requested += 1
        _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
               "Backup capture requested (bulk)", {})  # fmt: skip
    started = backup_tick.start_requested(db, current_user.userid)
    db.commit()
    return {
        "requested": requested,
        "started": started,
        "waiting": max(0, requested - started),
        "skipped": skipped,
    }


@router.post("/host/{host_id}/backup-restore")
def backup_restore(
    host_id: str,
    body: RestoreBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.RESTORE_FILES)
    host = _host_or_404(db, host_id)
    _validate_restore(body)
    policy = _ready_policy(db, host)
    package_restore.check(body, policy)
    # A restore (and its preview) mounts the repository on the host -- not
    # one from the off-site copy, which is read through its proxy instead.
    if not body.offsite:
        reach.refuse_if_blocked(db, host)
    # Four-eyes approval (27.2, Enterprise): held for a second person.
    held = four_eyes.hold(db, current_user, host, body)
    if held is not None:
        return held
    return restore_flow.perform(db, current_user, host, policy, body)


# The server's own backup (25.9): SysManage never holds its key.
ESCROW_ONLY = N_(
    "This backup is encrypted to your break-glass escrow key, which SysManage "
    "never holds. Restore it by hand with restate and that key, as the server "
    "recovery runbook describes."
)


def key_needed(where: str, policy: models.BackupPolicy) -> bool:
    """Does reading this repository need the policy's secret key on the host
    (24.6 S4)?  Then the run says ``needs_key`` and the agent fetches the key
    for that run only (``/api/agent/backup-key``).  In every edition: a lapsed
    license never locks anyone out of their own backups (Bryan, 2026-11-03).
    HTTP 409 when the host's restate cannot take the key (``decrypt_with``)."""
    if not jobs.needs_secret_key(where, policy):
        return False
    # The repository before a tenant-keyed one reads with the keys SysManage
    # holds (28.5): only the current one is refused.
    if where == jobs.CURRENT and jobs.escrow_keyed(policy):
        raise HTTPException(status_code=409, detail=tenant_key.refusal_text(policy))
    if "decrypt" not in jobs.abilities(policy):
        raise HTTPException(
            status_code=409,
            detail=_("This host's restate cannot do this yet; upgrade restate"),
        )
    return True


def _readable_repository(snapshot, policy, host) -> str:
    """The repository a restore or listing reads; HTTP 409 when the policy
    no longer keeps the one that holds the snapshot."""
    where = jobs.snapshot_repository(snapshot, policy, host)
    if where is None:
        raise HTTPException(
            status_code=409,
            detail=_("This snapshot's repository is no longer kept"),
        )
    return where


def _restore_audit_text(body: RestoreBody) -> str:
    text = package_restore.audit_text(body)
    if text:
        return text
    if body.in_place:
        return (
            "Backup restore into place previewed"
            if body.dry_run
            else "Backup restore into place requested"
        )
    return (
        "Backup restore preview requested"
        if body.dry_run
        else "Backup restore to staging requested"
    )


# --- runs -----------------------------------------------------------------


@router.get("/backups/runs")
def list_runs(
    host_id: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_tenant_db),
    include_cleared: bool = False,
) -> Dict[str, Any]:
    query = db.query(models.BackupRun)
    if host_id:
        host = _host_or_404(db, host_id)
        policy = _policy_of(db, host)
        if policy is None:
            return {"total": 0, "runs": []}
        query = query.filter(models.BackupRun.policy_id == policy.id)
    if action:
        query = query.filter(models.BackupRun.action == action)
    else:  # every folder opened while browsing is a run; keep them off the list
        query = query.filter(models.BackupRun.action != jobs.LIST)
    if not include_cleared:
        query = query.filter(models.BackupRun.dismissed_at.is_(None))
    total = query.count()
    rows = (
        query.order_by(models.BackupRun.queued_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {"total": total, "runs": [views.run_dict(r) for r in rows]}


@router.post("/backups/runs/clear")
def clear_runs(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Clear the job list: finished runs leave it; queued and running ones
    stay.  Nothing is deleted -- the scheduler and the status read history,
    and the audit log records each run's own changes as well as this."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    now = jobs.now()
    cleared = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.status.in_(jobs.FINAL),
            models.BackupRun.dismissed_at.is_(None),
        )
        .update({models.BackupRun.dismissed_at: now}, synchronize_session=False)
    )
    _audit(db, current_user, EntityType.BACKUP, None, "backups",
           "Backup job list cleared", {"runs": cleared})  # fmt: skip
    db.commit()
    return {"cleared": cleared}


@router.get("/backups/runs/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    key = _uuid_or_404(run_id, _("Backup run not found"))
    run = db.query(models.BackupRun).filter(models.BackupRun.id == key).first()
    if run is None:
        raise HTTPException(status_code=404, detail=_("Backup run not found"))
    out = views.run_dict(run)
    if run.action == jobs.RESTORE:
        out["in_place"] = bool((out.get("parameters") or {}).get("in_place"))
        out["staging_path"] = None if out["in_place"] else _staging_path(run)
    return out


def _staging_path(run: models.BackupRun) -> str:
    """Where the restore landed, as restate reports it (``restore.root``):
    the agent keeps its staging directory beside its own database, which is
    not always /var/lib/sysmanage-agent (a source checkout keeps it there)."""
    try:
        result = json.loads(run.result) if run.result else {}
    except ValueError:
        result = {}
    restore = result.get("restore") if isinstance(result, dict) else None
    root = restore.get("root") if isinstance(restore, dict) else None
    return (
        root
        if isinstance(root, str) and root.startswith("/")
        else jobs.staging_dir(run.id)
    )
