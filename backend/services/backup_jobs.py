# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup jobs with restate (ROADMAP Phase 24): what is sent, and to whom.

The protocol, shared with the agent:

* ``backup_configure`` -- ``{policy_id, role, target: {mount_point,
  repo_dir}, jobs}``.  ``role`` is ``host`` (the backed-up host:
  ``capture``, ``snapshots``, ``estimate`` -- it NEVER prunes) or
  ``storage`` (the target's storage host, the NAS's own agent: ``seal``,
  ``prune``, ``check``), whose ``mount_point`` is the storage path.  The
  agent writes the root-owned restate job files from these, setting the
  command, repository, result and progress paths itself -- and refuses a
  server that sends any of them.  (Encryption, Pro+ later: the armored
  public key would go at the top level as ``encrypt_key``.)  The policy's
  ``config_version`` is NOT sent; it is kept on the run row, and the
  agent's success acknowledges it.
* ``backup_run`` -- ``{run_id, policy_id, action}``; the agent answers
  ``started`` at once, or refuses (``not_configured``, ``busy``, ...).
* ``backup_restore`` -- ``{run_id, policy_id, snapshot, include, exclude,
  dry_run, allow_unverified}``; always into the agent's staging directory.

The repository size comes from each capture's ``repository_bytes``; a
storage-side ``du`` is a follow-up.

Append-only is the storage host's job, not restate's: a root attacker on the
backed-up host would simply not pass the flag.  So every good capture is
followed, on the storage host, by ``seal`` (a ZFS snapshot, or a read-only
btrfs snapshot of ``storage_path`` into ``btrfs_snapshot_dir``, when the
target has one) and only then ``prune`` -- never a prune on the host itself.

"""

import json
import logging
import posixpath
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session, object_session

from backend.persistence import models
from backend.services import backup_proxy as proxy
from backend.services.backup_run_index import (  # noqa: F401  pylint: disable=unused-import
    latest_run,  # re-exported: callers use jobs.latest_run
)
from backend.services import backup_server_paths as server_paths
from backend.services import config_mgmt_dispatch
from backend.services.agent_capability_service import get_capability_report
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

GROUP = "backup"
SYSTEM_ACTOR = "system:backup-scheduler"

HOST_ACTIONS = ("capture", "snapshots", "estimate")
# ``prepare`` is started by an administrator: the storage host gives the
# repository its own dataset / subvolume and makes the repository.
STORAGE_ACTIONS = (
    "seal", "prune", "check", "du", "repack", "prepare", "protect", "signatures",
)  # fmt: skip
# restate ``snapshots`` on the STORAGE host, checked against the signer's
# public key: which snapshots are signed, from the trusted side.
SIGNATURES = "signatures"
PREPARE = "prepare"
# Read-only host jobs started from the UI (restate 2.1.0.4+): browse one
# directory of a snapshot, and what changed since one.
LIST = "list"
STATUS = "status"
BROWSE_ACTIONS = (LIST, STATUS)
# Pro+ scheduled verification: ``check --read-all`` on the backed-up host
# (it holds the keys for one job; the storage host never does).
VERIFY = "verify"
# Pro+ drift timeline (24.7): two snapshots compared by package, on the host.
DIFF = "diff"
CONFIGURE = "configure"
RESTORE = "restore"

QUEUED, RUNNING = "queued", "running"
PENDING = (QUEUED, RUNNING)
# restate's words (exits 0,1,3,2,4,5) + ``interrupted``: a restart (2026-12-20)
FINAL = ("ok", "different", "incomplete", "failed", "untrusted", "busy", "interrupted")
INTERRUPTED, RETRY_SOON = "interrupted", ("busy", "interrupted")
GOOD_CAPTURE = ("ok", "incomplete")
SEAL_MODES = ("none", "zfs_snapshot", "btrfs_snapshot")

# Where the agent stages a restore (the agent's own, never the live tree).
STAGING_ROOT = "/var/lib/sysmanage-agent/restore"

_FQDN_UNSAFE = re.compile(r"[^a-z0-9.-]+")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def repo_dir(host: models.Host) -> str:
    """``<fqdn>-<first 8 hex of the host id>``: keyed by the id so a renamed
    or reinstalled host keeps its history, readable thanks to the name."""
    fqdn = _FQDN_UNSAFE.sub("-", (host.fqdn or "host").lower()).strip(".-") or "host"
    short = uuid.UUID(str(host.id)).hex[:8]
    return f"{fqdn}-{short}"


def policy_repo_dir(policy: models.BackupPolicy, host: models.Host) -> str:
    """The policy's CURRENT repository directory: its own once encryption has
    started a new repository (Pro+ backup_engine), else ``repo_dir``."""
    return policy.repository_dir or repo_dir(host)


def snapshot_repo_dir(snapshot: models.BackupSnapshot, host: models.Host) -> str:
    """Which repository holds a snapshot (NULL = the default one)."""
    return snapshot.repository_dir or repo_dir(host)


def in_previous_repository(
    snapshot: models.BackupSnapshot, policy: models.BackupPolicy, host: models.Host
) -> bool:
    """The snapshot is in the repository before the current one."""
    return (
        bool(policy.previous_repository_dir)
        and snapshot_repo_dir(snapshot, host) == policy.previous_repository_dir
    )


def encrypted(policy: models.BackupPolicy) -> bool:
    """The CURRENT repository is encrypted (its key is in OpenBAO).  The
    public key is sent whether or not backup_engine is loaded now: an
    encrypted repository refuses a capture without it, so a lapsed license
    must not stop backups."""
    return bool(policy.encrypt_public_key)


def escrow_keyed(policy: models.BackupPolicy) -> bool:
    """The CURRENT repository is encrypted to a PUBLIC key whose secret half
    never touches the server -- the operator's escrow key (the server's own
    backup, 25.9) or a tenant's own key (28.5) -- so SysManage cannot
    restore, browse or verify it: a runbook does, by hand."""
    marks = ("server_preset", "tenant_keyed")
    held = any(getattr(policy, mark, False) for mark in marks)
    return encrypted(policy) and held and not getattr(policy, "encrypt_key_ref", None)


def _previous(policy: models.BackupPolicy) -> Dict[str, Any]:
    """The repository before an encrypted one, for restores from it (read
    through the proxy: ``previous_url``)."""
    if not policy.previous_repository_dir:
        return {}
    return {"previous": {"repo_dir": policy.previous_repository_dir}}


CURRENT = "current"
PREVIOUS = "previous"


def snapshot_repository(
    snapshot: models.BackupSnapshot, policy: models.BackupPolicy, host: models.Host
) -> Optional[str]:
    """CURRENT, PREVIOUS, or None when no repository the policy keeps holds
    it any more."""
    where = snapshot_repo_dir(snapshot, host)
    if where == policy_repo_dir(policy, host):
        return CURRENT
    if where == policy.previous_repository_dir:
        return PREVIOUS
    return None


def needs_secret_key(where: Optional[str], policy: models.BackupPolicy) -> bool:
    """Reading this repository's indexes needs the secret key (restore,
    browse, what changed): the current one when it is encrypted.  The one
    before is plain, or (28.5) sealed to keys in OpenBAO before the tenant's."""
    if where == PREVIOUS:
        from backend.services import backup_tenant_key  # noqa: PLC0415

        return backup_tenant_key.previous_sealed(policy)
    return where == CURRENT and encrypted(policy)


def current_repository_has_snapshots(db: Session, policy: models.BackupPolicy) -> bool:
    """The policy's CURRENT repository exists: it holds a snapshot."""
    in_current = (
        models.BackupSnapshot.repository_dir.is_(None)
        if policy.repository_dir is None
        else models.BackupSnapshot.repository_dir == policy.repository_dir
    )
    return (
        db.query(models.BackupSnapshot.id)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.gone_at.is_(None),
            in_current,
        )
        .first()
        is not None
    )


def staging_dir(run_id: Any) -> str:
    return f"{STAGING_ROOT}/{run_id}"


def equipped(host: Optional[models.Host]) -> Tuple[bool, Optional[str]]:
    """Can this host's agent run backup jobs?  ``(True, None)``, or False
    with why: the agent's own reason (``missing_tool``, ``tool_outdated``),
    ``agent_outdated`` (it predates backups, or still wants an NFS client),
    or ``no_host``."""
    if host is None:
        return False, "no_host"
    report = get_capability_report(host)
    if not report:
        return False, "agent_outdated"
    unavailable = report.get("unavailable") or {}
    if GROUP in unavailable:
        return False, _agent_reason(unavailable[GROUP])
    not_applicable = report.get("not_applicable") or {}
    if GROUP in not_applicable:
        if str(getattr(host, "platform", "") or "").lower().startswith("win"):
            # Not "does not apply": Windows has files worth backing up, but
            # restate does not run there yet (28.16 G19).  Said plainly.
            return False, "windows_not_built"
        return False, _agent_reason(not_applicable[GROUP])
    if GROUP in (report.get("capabilities") or []):
        return True, None
    return False, "agent_outdated"


# What an agent from before 28.10 says when it wants an NFS client for
# backups: a newer agent backs up through restate-proxy and needs none.
_NFS_CLIENT_REASONS = ("missing_nfs_client", "no_nfsv4_client")


def _agent_reason(reason: Any) -> str:
    reason = str(reason)
    return "agent_outdated" if reason in _NFS_CLIENT_REASONS else reason


def nfs_held(db: Session, host: Optional[models.Host]) -> bool:
    """The host's policy is on a target still on NFS (28.10): it is sent
    nothing, and the Backups page says why (``proxy.NFS_RETIRED``)."""
    if host is None:
        return False
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    return policy is not None and proxy.nfs_retired(target_of(db, policy))


def _json_strings(text: Optional[str]) -> List[str]:
    try:
        values = json.loads(text) if text else []
    except ValueError:
        return []
    if not isinstance(values, list):
        return []
    return [str(v) for v in values if isinstance(v, str)]


def quiesce_names(policy: models.BackupPolicy) -> List[str]:
    available = _json_strings(policy.available_hooks)
    return server_paths.hooks(policy, _json_strings(policy.quiesce_with), available)


def hook_options(policy: models.BackupPolicy) -> List[str]:
    """``hook_option`` for the capture: the server's own policy only (25.9)."""
    return server_paths.hook_options(
        policy, quiesce_names(policy), _json_strings(policy.host_abilities)
    )


def capture_hooks(policy: models.BackupPolicy) -> Tuple[List[str], List[str]]:
    """What a configure reply can change in the capture job: the hooks it
    names and their settings (both follow what the host reports)."""
    return quiesce_names(policy), hook_options(policy)


def path_rules(policy: models.BackupPolicy) -> Dict[str, List[str]]:
    """The operator's ``keep_paths`` / ``skip_paths``, only those set."""
    rules = {
        "keep_paths": _json_strings(policy.keep_paths),
        # The server's own policy (25.9) always leaves its OpenBAO secrets out.
        "skip_paths": server_paths.skip_rules(policy, _json_strings(policy.skip_paths)),
    }
    return {key: value for key, value in rules.items() if value}


# A Mac mounts its storage under /Volumes (25.8): its system volume is read-only,
# so no /mnt or /srv can be made there, and /Volumes is where macOS mounts go.
DARWIN_MOUNT_ROOT = "/Volumes"
DARWIN_PLATFORMS = ("macOS", "Darwin")


def host_mount_point(target: models.BackupTarget, host: models.Host) -> str:
    """The target's mount point as the host's agent checks it (the root its
    repository path is under), or on a Mac the same name under /Volumes."""
    if (host.platform or "") in DARWIN_PLATFORMS:
        name = posixpath.basename(target.host_mount_point.rstrip("/"))
        return posixpath.join(DARWIN_MOUNT_ROOT, name or "sysmanage-backups")
    return target.host_mount_point


def host_configuration(
    policy: models.BackupPolicy, target: models.BackupTarget, host: models.Host
) -> Dict[str, Any]:
    """The host's job files.  Never an NFS source or previous NFS path
    (28.10): the host captures and reads through restate-proxy."""
    out: Dict[str, Any] = {
        "policy_id": str(policy.id),
        "role": "host",
        "target": {
            "mount_point": host_mount_point(target, host),
            "repo_dir": policy_repo_dir(policy, host),
            **_previous(policy),
            # restate-proxy (25.5): where the host captures and reads its
            # repository over HTTPS.
            **proxy.host_proxy(policy, target, host),
        },
        "jobs": {
            "capture": {
                "all": False,
                "baseline_content": False,
                "quiesce": server_paths.quiesce(policy),
                "quiesce_with": quiesce_names(policy),
                **(
                    {"hook_option": hook_options(policy)}
                    if hook_options(policy)
                    else {}
                ),
                **path_rules(policy),
            },
            "snapshots": {},
            "estimate": dict(path_rules(policy)),
        },
    }
    if encrypted(policy):
        # The agent installs it root-owned and adds ``encrypt_to`` to the
        # capture; it never receives the secret key here.
        out["encrypt_key"] = policy.encrypt_public_key
    # The snapshot signer's PUBLIC keys (Pro+ 24.6, 28.18): restores check
    # each snapshot's signatures against them (backup_signing).
    out.update(_signing().host_trusted_keys(policy, target))
    return out


def _signing():
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_signing  # noqa: PLC0415

    return backup_signing


DEFAULT_SERVICE_ACCOUNT = "restate"
# The storage host backing up its own OS (24.13): one policy, both sides.
SELF_ROLE = "self"


def is_self(policy: models.BackupPolicy, target: Optional[models.BackupTarget]) -> bool:
    """The storage host's own policy: it captures itself, locally."""
    return target is not None and str(policy.host_id) == str(target.storage_host_id)


def self_configuration(
    policy: models.BackupPolicy, target: models.BackupTarget, host: models.Host
) -> Dict[str, Any]:
    """The storage host's own backup: its capture side and its repository's
    storage side in one configure, the repository on its own storage path,
    written locally (no proxy, no previous repository).  What
    it leaves out -- the backups, the data pools -- its agent decides."""
    capture_side = host_configuration(policy, target, host)
    storage_side = storage_configuration(policy, target, host)
    out = dict(capture_side)
    out["role"] = SELF_ROLE
    out["target"] = {
        "mount_point": target.storage_path,
        "repo_dir": policy_repo_dir(policy, host),
        "service_account": target.service_account or DEFAULT_SERVICE_ACCOUNT,
    }
    out["jobs"] = {**capture_side["jobs"], **storage_side["jobs"]}
    return out


def storage_configuration(
    policy: models.BackupPolicy, target: models.BackupTarget, host: models.Host
) -> Dict[str, Any]:
    """The storage host's jobs for ONE backed-up host's repository."""
    out = {
        "policy_id": str(policy.id),
        "role": "storage",
        "target": {
            "mount_point": target.storage_path,
            "repo_dir": policy_repo_dir(policy, host),
            # The account the repository belongs to on the storage host.
            "service_account": target.service_account or DEFAULT_SERVICE_ACCOUNT,
        },
        "jobs": {
            "seal": seal_job(target),
            "prune": prune_keep(policy),
            "check": {"read_all": False},
            # After each prune: the repository's size and what each
            # snapshot alone would free (pack lists only; no key needed).
            "du": {},
            # Rewrite old packs as seekable ones (restate 2.0.0.8+; the agent
            # installs it only where restate has it).  Started by hand.
            "repack": {},
            # After each capture: finished packs and snapshots root's and
            # read-only -- hosts append only (restate 2.1.0.1+; installed only
            # where restate has it, which the configure reply says).
            "protect": {},
        },
    }
    if storage_lists_signatures(policy):
        # Started after a lost catalog is rebuilt (du): which snapshots the
        # signer signed, checked here rather than taken from the host.
        out["jobs"][SIGNATURES] = {}
        out.update(_signing().storage_trusted_keys(policy, target))
    if encrypted(policy) and proxy.uses_proxy(target):
        # restate-proxy (25.5): through a proxy the host cannot make its
        # repository, so the storage host's prepare does -- encrypted to this
        # PUBLIC key (restate init --encrypt-to).  Never the secret key.
        out["encrypt_key"] = policy.encrypt_public_key
    return out


# Every ability the storage agent reports that the server acts on; one missing here
# is silently dropped (keep_snapshot, proxy_bandwidth until 2026-11-20; rekey_sums,
# copy_rewrap until 2026-12-28: those steps were never offered).
STORAGE_ABILITIES = (
    "keep_yearly",
    "keep_snapshot",
    "sign",
    SIGNATURES,
    "proxy_bandwidth",
    # The storage agent copies into a repository behind restate-proxy and
    # takes ``replicas`` in its configure (off-site copies, 27.3).
    "replica_copy",
    "clone_vm",  # writes a clone's VM seed from a snapshot (restate 3.5.0.2, 27.2)
    # Its restate-proxy takes post_quantum_tls (restate 5.3.0.0, 28.18).
    "proxy_post_quantum",
    "post_quantum_keys",  # its restate AND proxy seal to ML-KEM keys (5.1+)
    "dual_signatures",  # restate + proxy 5.4: both signatures (28.18)
    "trusted_pq_file",  # its agent stores the signer's PQ key (3.16.1.52)
    "rekey_undo",  # restate + proxy 5.5: a rekey's journal dropped (28.18)
    # Backups of hosts that are gone (28.24): its restate lists every
    # repository under a path (``repos``) and removes a whole one
    # (``destroy``); backup_gone_runs asks only then.
    "repo_list", "repo_destroy",
    "key_host_grant",  # a read grant for the tenant's key host (28.5)
    "rekey_sums", "copy_rewrap", "rekey_rewrap",  # restate 6.0.0.10 / rekey --rewrap
)  # fmt: skip


# Abilities whose arrival changes what the storage host's configure holds.
_CONFIGURE_ABILITIES = {SIGNATURES, "replica_copy", "proxy_post_quantum",
                        "dual_signatures", "trusted_pq_file"}  # fmt: skip


def store_storage_abilities(policy: Optional[models.BackupPolicy], found: Any) -> None:
    """What the storage host's restate offers (yearly retention): a policy
    may keep yearly snapshots only where the prune that honors them runs.
    An older agent reports nothing, which leaves what was known.  A storage
    agent that newly lists signatures gets its job file on the next tick:
    the configure it answered was built before the server knew."""
    if policy is None or not isinstance(found, list):
        return
    before = set(storage_abilities(policy))
    policy.storage_abilities = json.dumps(sorted(set(found) & set(STORAGE_ABILITIES)))
    # A new ability the next configure uses: signatures, off-site copies, or
    # a restate-proxy that takes post_quantum_tls (sent as soon as it can be).
    if (set(storage_abilities(policy)) - before) & _CONFIGURE_ABILITIES:
        policy.config_version += 1


def storage_lists_signatures(policy: models.BackupPolicy) -> bool:
    """The storage host's agent reported it can list signatures there."""
    try:
        found = json.loads(policy.storage_abilities or "[]")
    except ValueError:
        return False
    return isinstance(found, list) and SIGNATURES in found


def seal_job(target: models.BackupTarget) -> Dict[str, Any]:
    """The storage side's seal job: ``{"mode": "none"}``, a ZFS snapshot of
    the dataset, or a read-only btrfs snapshot of the storage path."""
    mode = target.seal_mode or "none"
    keep = seal_keep_days(target)
    if mode == "zfs_snapshot":
        return {"mode": mode, "dataset": target.zfs_dataset, "keep_days": keep}
    if mode == "btrfs_snapshot":
        return {
            "mode": mode,
            "subvolume": target.storage_path,
            "snapshot_dir": target.btrfs_snapshot_dir,
            "keep_days": keep,
        }
    return {"mode": "none"}


DEFAULT_SEAL_KEEP_DAYS = 14
# restate's plaintext write cache on each host of an encrypted repository.
DEFAULT_CACHE_BUDGET_GB = 20


def cache_budget_gb(target: models.BackupTarget) -> int:
    """When a host's write cache counts as over budget (GB)."""
    return getattr(target, "cache_budget_gb", None) or DEFAULT_CACHE_BUDGET_GB


def seal_keep_days(target: models.BackupTarget) -> int:
    """How long the storage host keeps its seals (the newest always stays)."""
    return getattr(target, "seal_keep_days", None) or DEFAULT_SEAL_KEEP_DAYS


def _queue(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    run_host_id: Any,
    action: str,
    command_type: CommandType,
    parameters: Dict[str, Any],
    actor: str,
    record: Optional[Dict[str, Any]] = None,
) -> models.BackupRun:
    """Queue one command; ``record`` is kept on the run but never sent.  A
    ``run_id`` the caller chose (a clone's proxy client names it) is kept.
    Nothing is sent for a target whose restate-proxy is not set up yet."""
    proxy.refuse_pending(target_of(db, policy))
    run_id = as_uuid(parameters.get("run_id")) or uuid.uuid4()
    parameters = {"run_id": str(run_id), **parameters}
    run = models.BackupRun(
        id=run_id,
        policy_id=policy.id,
        host_id=run_host_id,
        action=action,
        status=QUEUED,
        queued_at=now(),
        requested_by=actor,
        parameters=json.dumps({**parameters, **(record or {})}),
    )
    db.add(run)
    db.flush()
    run.command_id = config_mgmt_dispatch.queue_command(
        db, run_host_id, command_type, parameters
    )
    db.flush()
    return run


def queue_command(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    run_host_id: Any,
    action: str,
    command_type: CommandType,
    parameters: Dict[str, Any],
    record: Optional[Dict[str, Any]] = None,
) -> models.BackupRun:
    """Queue a command whose payload the caller built (off-site copies,
    backup_replicas): stored as ``action``, sent as ``parameters``."""
    return _queue(
        db, policy, run_host_id, action, command_type, parameters, SYSTEM_ACTOR,
        record=record,
    )  # fmt: skip


def as_uuid(value: Any) -> Optional[uuid.UUID]:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def queue_configure(
    db: Session,
    policy: models.BackupPolicy,
    target: models.BackupTarget,
    host: models.Host,
    role: str,
    actor: str = SYSTEM_ACTOR,
) -> models.BackupRun:
    """Send the host (or the storage host) this policy's job files."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_replicas  # noqa: PLC0415

    # A proxy target with no proxy address yet, or one still on NFS: nothing.
    proxy.refuse_pending(target)
    if role == SELF_ROLE:
        payload = self_configuration(policy, target, host)
        run_host = host.id
        # Off-site copies (27.3): the server's own backup most of all.
        backup_replicas.ensure(db, policy, target, host)
        payload.update(backup_replicas.source_block(db, policy))
    elif role == "storage":
        payload = storage_configuration(policy, target, host)
        # restate-proxy (25.5): this host's grants, and the target's clients.
        payload["target"].update(proxy.storage_proxy(db, policy, target, host))
        # Off-site copies (27.3): where this repository is copied to.
        backup_replicas.ensure(db, policy, target, host)
        payload.update(backup_replicas.source_block(db, policy))
        run_host = target.storage_host_id
    else:
        payload = host_configuration(policy, target, host)
        run_host = host.id
        # Off-site copies (27.3): where the host can restore from them.
        payload.update(backup_replicas.host_block(db, policy))
    return _queue(
        db,
        policy,
        run_host,
        CONFIGURE,
        CommandType.BACKUP_CONFIGURE,
        payload,
        actor,
        record={"config_version": policy.config_version},
    )


def queue_run(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    run_host_id: Any,
    action: str,
    actor: str = SYSTEM_ACTOR,
    record: Optional[Dict[str, Any]] = None,
) -> models.BackupRun:
    """Run one configured job: a host action on the host, a storage action on
    the storage host.  The caller picks the right host."""
    if action not in HOST_ACTIONS + STORAGE_ACTIONS:
        raise ValueError(f"unknown backup action {action!r}")
    # What it runs with: a prepare's address (a later change re-prepares), a
    # capture's repository and encryption, a prune's keep rules (27.4).
    from backend.services.backup_job_files import run_record  # noqa: PLC0415

    record = run_record(policy, action, record)
    return _queue(
        db,
        policy,
        run_host_id,
        action,
        CommandType.BACKUP_RUN,
        {
            "policy_id": str(policy.id),
            "action": action,
            **_prepare_names(db, policy, action),
        },
        actor,
        record=record,
    )


def _prepare_names(db: Session, policy, action: str) -> Dict[str, str]:
    """A prepare names the repository and account it is for, so the
    agent's root helper (which checks both when present) can refuse a
    signed prepare reused for another repository.  Same path the agent
    builds: the target's storage path joined with the repository dir."""
    if action != PREPARE:
        return {}
    target = target_of(db, policy)
    host = db.get(models.Host, policy.host_id) if policy.host_id else None
    if target is None or host is None or not target.storage_path:
        return {}
    return {
        "repository": posixpath.normpath(
            posixpath.join(target.storage_path, policy_repo_dir(policy, host))
        ),
        "service_account": target.service_account or DEFAULT_SERVICE_ACCOUNT,
    }


_RESTORE_OPTIONS = frozenset(
    {"in_place", "previous", "needs_key", "packages", "offsite"}
)


def queue_restore(  # pylint: disable=too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    host: models.Host,
    snapshot: str,
    include: List[str],
    dry_run: bool,
    allow_unverified: bool,
    actor: str,
    exclude: Optional[List[str]] = None,
    **options: Any,
) -> models.BackupRun:
    """Restore into the agent's staging directory, or (``in_place``) over the
    host's own files; the agent chooses the root either way.  ``options``:
    ``in_place``, ``previous`` (the previous repository), ``needs_key``,
    ``packages`` (Pro+ 24.6: the snapshot's packages back first) and
    ``offsite`` (an off-site copy's id) -- nothing else."""
    unknown = set(options) - _RESTORE_OPTIONS
    if unknown:
        raise TypeError(f"queue_restore: unknown options {sorted(unknown)}")
    in_place, previous = options.get("in_place", False), options.get("previous", False)
    needs_key, packages = options.get("needs_key", False), options.get(
        "packages", False
    )
    offsite = options.get("offsite")
    return _queue(
        db,
        policy,
        host.id,
        RESTORE,
        CommandType.BACKUP_RESTORE,
        {
            "policy_id": str(policy.id),
            "snapshot": snapshot,
            "include": list(include),
            "exclude": list(exclude or []),
            "dry_run": bool(dry_run),
            "allow_unverified": bool(allow_unverified),
            "in_place": bool(in_place),
            **({"packages": True} if packages else {}),
            **({"previous": True} if previous else {}),
            # From the off-site copy (27.3): through its target's proxy.
            **({"offsite": offsite} if offsite else {}),
            # Never the key itself (this goes through the queue and the run
            # row): the agent fetches it for this run (backup_key_release).
            **({"needs_key": True} if needs_key else {}),
        },
        actor,
    )


def queue_browse(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    host: models.Host,
    action: str,
    snapshot: Optional[str],
    path: Optional[str],
    actor: str,
    previous: bool = False,
    needs_key: bool = False,
    offsite: Optional[str] = None,
) -> models.BackupRun:
    """A snapshot listing or a what-changed check on the host itself
    (``previous``: in the repository before an encrypted one; ``offsite``:
    in that off-site copy, 27.3)."""
    if action not in BROWSE_ACTIONS:
        raise ValueError(f"unknown browse action {action!r}")
    params: Dict[str, Any] = {"policy_id": str(policy.id), "action": action}
    if previous:
        params["previous"] = True
    if needs_key:
        params["needs_key"] = True  # fetched by the agent, never sent here
    if offsite:
        params["offsite"] = offsite
    if snapshot:
        params["snapshot"] = snapshot
    if action == LIST:
        params["path"] = path or "/"
    return _queue(db, policy, host.id, action, CommandType.BACKUP_RUN, params, actor)


def queue_verify(
    db: Session, policy: models.BackupPolicy, host_id: Any, needs_key: bool = False
) -> models.BackupRun:
    """A full-read check of the host's current repository, on the host."""
    params: Dict[str, Any] = {"policy_id": str(policy.id), "action": VERIFY}
    if needs_key:
        params["needs_key"] = True  # fetched by the agent, never sent here
    return _queue(
        db, policy, host_id, VERIFY, CommandType.BACKUP_RUN, params, SYSTEM_ACTOR
    )


# Grandfather-father-son counts a prune keeps beside keep_last (q67).
GFS_KEYS = ("keep_daily", "keep_weekly", "keep_monthly", "keep_yearly")


def prune_keep(policy: models.BackupPolicy) -> Dict[str, int]:
    """The storage-side prune's keep rules: keep_last, plus each
    grandfather-father-son count that is set.  Sent whatever the license:
    a lapsed one must never make a prune delete history the operator chose
    to keep (setting them is what needs Pro+)."""
    keep = {"keep_last": policy.keep_last}
    # A tenant on the operator's pool: never fewer than its plan guarantees
    # (27.4), whatever the license -- it only ever keeps more.
    from backend.services.backup_quota import retention_floor  # noqa: PLC0415

    floor = retention_floor(policy)
    if floor and floor > (policy.keep_last or 0):
        keep["keep_last"] = floor
    for key in GFS_KEYS:
        value = getattr(policy, key, None)
        if value:
            keep[key] = int(value)
    # Legal hold (27.2): held snapshots are kept too -- whatever the license,
    # so a lapse never deletes held data.  Only placed where the storage
    # host's restate has ``keep_snapshot``; an older one refuses the key.
    held = held_snapshots(policy)
    if held:
        keep["keep_snapshot"] = held
    return keep


def held_snapshots(policy: models.BackupPolicy) -> List[str]:
    """The snapshots under a legal hold not yet released, oldest first."""
    session = object_session(policy)
    if session is None or policy.id is None:
        return []
    rows = (
        session.query(models.BackupLegalHold.snapshot)
        .filter(
            models.BackupLegalHold.policy_id == policy.id,
            models.BackupLegalHold.released_at.is_(None),
        )
        .order_by(models.BackupLegalHold.snapshot)
        .all()
    )
    return sorted({name for (name,) in rows})


def abilities(policy: models.BackupPolicy) -> List[str]:
    """What the host's restate offers beyond the 2.0 contract."""
    return _json_strings(getattr(policy, "host_abilities", None))


def storage_abilities(policy: models.BackupPolicy) -> List[str]:
    """What the storage host's restate offers for this policy (keep_yearly)."""
    return _json_strings(getattr(policy, "storage_abilities", None))


def target_storage_abilities(db: Session, target_id: Any) -> Optional[List[str]]:
    """What the target's storage host's restate offers, as any policy on the
    target last heard it (they all share that storage host), or None before
    any has reported -- so a host's FIRST policy is not held to its own,
    still empty, report."""
    rows = (
        db.query(models.BackupPolicy.storage_abilities)
        .filter(
            models.BackupPolicy.target_id == target_id,
            models.BackupPolicy.storage_abilities.isnot(None),
        )
        .all()
    )
    if not rows:
        return None
    found = set()
    for (text,) in rows:
        found.update(_json_strings(text))
    return sorted(found)


def last_prepare(
    db: Session, policy: models.BackupPolicy
) -> Optional[models.BackupRun]:
    """The policy's latest successful storage prepare, or None (latest by
    when the server queued it: the agent's own times follow its clock)."""
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == PREPARE,
            models.BackupRun.status == "ok",
        )
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def awaiting_prepare(db: Session, policy: models.BackupPolicy) -> bool:
    """The storage host is preparing this host's repository, or owes one to
    the new repository encryption started (it was prepared before, not
    since): the host's job files wait for it, since through restate-proxy
    the host cannot make its repository itself."""
    if pending(db, policy.id, PREPARE):
        return True
    if not policy.encrypted_at:
        return False
    done = last_prepare(db, policy)
    # Server time on both sides (queued_at, encrypted_at): the agent's own
    # finish time would hold a host whose clock runs behind for good.
    return done is not None and done.queued_at < policy.encrypted_at


def pending(db: Session, policy_id: Any, action: str, host_id: Any = None) -> bool:
    """A run of ``action`` for this policy is still queued or running."""
    query = db.query(models.BackupRun.id).filter(
        models.BackupRun.policy_id == policy_id,
        models.BackupRun.action == action,
        models.BackupRun.status.in_(PENDING),
    )
    if host_id is not None:
        query = query.filter(models.BackupRun.host_id == host_id)
    return query.first() is not None


# Finished runs older than this are deleted by the scheduler -- except, for
# each policy, the newest run of each action and outcome, which the status
# column and the storage-side scheduling read.
RUN_RETENTION_DAYS = 30
RUN_RETENTION_BATCH = 5000


def prune_run_history(db: Session, now) -> int:
    """Delete old finished runs, keeping each (policy, action, status)'s
    newest.  Bounded per call; the next tick takes the rest."""
    cutoff = now - timedelta(days=RUN_RETENTION_DAYS)
    newest = (
        db.query(
            models.BackupRun.policy_id,
            models.BackupRun.action,
            models.BackupRun.status,
            func.max(models.BackupRun.queued_at),
        )
        .group_by(
            models.BackupRun.policy_id,
            models.BackupRun.action,
            models.BackupRun.status,
        )
        .all()
    )
    keep = {(str(p), a, s, q) for p, a, s, q in newest}
    old = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.status.in_(FINAL),
            models.BackupRun.queued_at < cutoff,
        )
        .order_by(models.BackupRun.queued_at)
        .limit(RUN_RETENTION_BATCH)
        .all()
    )
    removed = 0
    for run in old:
        if (str(run.policy_id), run.action, run.status, run.queued_at) in keep:
            continue
        db.delete(run)
        removed += 1
    # A folder listing is only read once, by the browser that asked: a day
    # is plenty, and there are many of them.
    listings = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.action == LIST,
            models.BackupRun.status.in_(FINAL),
            models.BackupRun.queued_at < now - timedelta(days=1),
        )
        .limit(RUN_RETENTION_BATCH)
        .all()
    )
    for run in listings:
        db.delete(run)
        removed += 1
    return removed


def targets(db: Session) -> List[models.BackupTarget]:
    """Every target, the default first (27.3: several are Enterprise)."""
    found = db.query(models.BackupTarget).order_by(models.BackupTarget.created_at).all()
    return sorted(found, key=lambda t: not t.is_default)


def default_target(db: Session) -> Optional[models.BackupTarget]:
    """Where a new host policy goes unless it names another target: the one
    marked default, else the oldest.  Community has only this one."""
    found = targets(db)
    return found[0] if found else None


def target_of(db: Session, policy) -> Optional[models.BackupTarget]:
    """The target ``policy``'s repository is on."""
    if policy is None or policy.target_id is None:
        return None
    return db.get(models.BackupTarget, policy.target_id)


def host_target(db: Session, host) -> Optional[models.BackupTarget]:
    """The target ``host`` backs up to: its policy's, else where a policy
    made now would go (the default)."""
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    return target_of(db, policy) if policy is not None else default_target(db)


def stored_on(db: Session, host) -> List[models.BackupTarget]:
    """The targets whose storage host ``host`` is."""
    return [t for t in targets(db) if str(t.storage_host_id) == str(host.id)]


def storage_host(db: Session, target: models.BackupTarget) -> Optional[models.Host]:
    if target is None or target.storage_host_id is None:
        return None
    return (
        db.query(models.Host).filter(models.Host.id == target.storage_host_id).first()
    )
