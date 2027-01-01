# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup results (ROADMAP Phase 24): record what restate said, then chain.

Two things come back for every job:

* the ``command_result`` for the queued command (did the agent accept it?) --
  for ``backup_configure`` that IS the answer: success acknowledges the
  policy's ``config_version`` for that role;
* for a run or a restore, later, ``backup_result`` -- restate's own status
  word and result JSON, stored as sent -- and along the way
  ``backup_progress``.

A good capture (``ok`` or ``incomplete``) is followed, on the storage host, by
``seal`` when the target seals, and ``prune`` only after the seal succeeded (a
failed seal holds the prune back: never delete history that is not yet
immutable).  The repository's size is each capture's ``repository_bytes``.
"""

import json
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_drift, backup_recovery_hooks, backup_rekey
from backend.services import backup_key_host_runs
from backend.services import backup_first_fit as first_fit
from backend.services import backup_gone_runs
from backend.services import backup_host_reply as host_reply
from backend.services import backup_job_files as job_files
from backend.services import backup_jobs as jobs
from backend.services import backup_network_mounts as network_mounts
from backend.services import backup_pool_usage as pool_usage
from backend.services import backup_proxy
from backend.services import backup_moves
from backend.services import backup_proxy_cert
from backend.services import backup_replicas
from backend.services import backup_signing
from backend.services import backup_storage_status as storage_status
from backend.services import backup_tick
from backend.services.restate_versions import note_version as _note_version

logger = logging.getLogger(__name__)

_MESSAGE_LIMIT = 1000


def _parse_time(value: Any) -> Optional[datetime]:
    """restate writes ``YYYY-MM-DDTHH:MM:SSZ``; store naive UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _run_by_command(db: Session, command_id: Any) -> Optional[models.BackupRun]:
    if not command_id:
        return None
    return (
        db.query(models.BackupRun)
        .filter(models.BackupRun.command_id == str(command_id))
        .first()
    )


def _run_by_id(db: Session, run_id: Any) -> Optional[models.BackupRun]:
    try:
        key = uuid.UUID(str(run_id))
    except (TypeError, ValueError):
        return None
    return db.query(models.BackupRun).filter(models.BackupRun.id == key).first()


def _parameters(run: models.BackupRun) -> Dict[str, Any]:
    try:
        value = json.loads(run.parameters) if run.parameters else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _policy(db: Session, run: models.BackupRun) -> Optional[models.BackupPolicy]:
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.id == run.policy_id)
        .first()
    )


# --- command_result -------------------------------------------------------


def _acknowledge(db: Session, run: models.BackupRun) -> None:
    params = _parameters(run)
    policy = _policy(db, run)
    version = _int(params.get("config_version"))
    if policy is None or version is None:
        return
    role = params.get("role")
    if role in ("storage", jobs.SELF_ROLE):
        policy.storage_acked_version = max(policy.storage_acked_version or 0, version)
    if role != "storage":  # host, or self: both sides on one machine (24.13)
        policy.host_acked_version = max(policy.host_acked_version or 0, version)
    if policy.capture_requested_at:  # a waiting Back up now may start (27.4)
        backup_tick.start_requested(db)
    # restate-proxy token rotation: the storage host holds the host's next
    # token and both sides are current, so the host may now switch to it.
    if backup_proxy.release_next(db, policy):
        backup_tick.configure_now(db)


def _storage_filesystem(db: Session, run: models.BackupRun, reply: Any) -> None:
    """A storage host's configure reply says which filesystem it is on."""
    if _parameters(run).get("role") not in ("storage", jobs.SELF_ROLE):
        return
    target = jobs.target_of(db, _policy(db, run))
    if target is not None and str(target.storage_host_id) == str(run.host_id):
        storage_status.record_storage_fs(target, reply)


def _superseded(run: models.BackupRun, policy: Optional[models.BackupPolicy]) -> bool:
    """A configure for an older version than the policy now has."""
    version = _int(_parameters(run).get("config_version"))
    return (
        run.action == jobs.CONFIGURE
        and policy is not None
        and version is not None
        and version < (policy.config_version or 0)
    )


def _dismiss_superseded_configures(db: Session, run: models.BackupRun) -> None:
    """A newer configure of the same side was accepted: earlier failed ones
    of that side are history, not problems (a new host's first configure is
    refused until the storage host has reported where its export is --
    production milsurpmonitor, 2026-10-31).  Hidden from the job list like
    "Clear" does; kept in the database and the audit log."""
    version = _int(_parameters(run).get("config_version"))
    if version is None:
        return
    for old in (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == run.policy_id,
            models.BackupRun.host_id == run.host_id,
            models.BackupRun.action == jobs.CONFIGURE,
            models.BackupRun.status == "failed",
            models.BackupRun.dismissed_at.is_(None),
        )
        .all()
    ):
        older = _int(_parameters(old).get("config_version"))
        if older is not None and older < version:
            old.dismissed_at = jobs.now()


def _store_protects(policy: Optional[models.BackupPolicy], installed: Any) -> None:
    """Did the storage host install the ``protect`` job (its restate has it)?"""
    if policy is not None and isinstance(installed, list):
        policy.storage_protects = "protect" in installed


def _reprotect(db: Session, run: models.BackupRun) -> None:
    """New job files on the storage host -- a restate upgrade among the
    reasons -- may change HOW protect protects (2.1.0.2 moved ZFS on FreeBSD
    from the sticky bit to an NFSv4 ACL; Linux then moved to the append-only
    and immutable flags, since Linux NFS clients refuse files they made in a
    sticky directory), and a capture cannot run against the old form.
    Protect once now, outside the capture chain."""
    policy = _policy(db, run)
    # Nothing to protect before the host's first capture has made the
    # repository: restate answers "not a restate repository" (production,
    # ubiquiti, 2026-10-25); the capture's own chain protects it then.
    if (
        policy is not None
        and policy.storage_protects
        and jobs.current_repository_has_snapshots(db, policy)
    ):
        _storage_next(db, policy, "protect", record={"chain": False})


def _prepare_new_repository(db: Session, run: models.BackupRun) -> bool:
    """Encryption started a new repository (Pro+ backup_engine): once the
    storage host has its job files, prepare the new repository's dataset and
    the repository -- the administrator asked for it by turning encryption on.  Only
    where storage was prepared before (a hand-made layout stays the
    administrator's), and once."""
    policy = _policy(db, run)
    if (
        policy is None
        or not policy.encrypted_at
        or jobs.pending(db, policy.id, jobs.PREPARE)
    ):
        return False
    done = jobs.last_prepare(db, policy)
    if done is None or done.queued_at >= policy.encrypted_at:
        return False
    logger.info(
        "Backup policy %s: preparing storage for the new encrypted repository %s",
        policy.id,
        policy.repository_dir,
    )
    jobs.queue_run(db, policy, run.host_id, jobs.PREPARE)
    return True


def _refused(db: Session, run: models.BackupRun, code: str) -> None:
    """The agent would not run it.  ``busy`` is retried by the scheduler;
    ``not_configured`` means its job files are gone -- forget the
    acknowledgment so the scheduler sends them again."""
    run.status = "busy" if code == "busy" else "failed"
    run.finished_at = jobs.now()
    run.message = code[:_MESSAGE_LIMIT]
    policy = _policy(db, run)
    if _superseded(run, policy):
        # Refused, but a newer version is already on its way (or will be at
        # once): not a failure worth showing.
        run.dismissed_at = jobs.now()
        backup_tick.configure_now(db)
    if run.action == backup_signing.SIGN and policy is not None:
        # A storage host that cannot sign (or got no key) never holds back
        # protect: the snapshot just stays unsigned.
        _after_sign(db, run, policy, {})
        return
    if (
        code == "not_configured"
        and policy is not None
        and run.action not in (*jobs.BROWSE_ACTIONS, jobs.DIFF)
    ):
        if str(run.host_id) == str(policy.host_id):
            policy.host_acked_version = 0
        else:
            policy.storage_acked_version = 0
    logger.warning(
        "Backup %s for policy %s refused by host %s: %s",
        run.action,
        run.policy_id,
        run.host_id,
        code,
    )


def record_command_result(db: Session, message_data: Dict[str, Any]) -> bool:
    """The agent's answer to a queued backup command; False when it answers
    none of ours.  The caller commits."""
    run = _run_by_command(db, message_data.get("command_id"))
    if run is None:
        # A repository listing or removal (28.24), or none of ours.
        return backup_gone_runs.record_command_result(db, message_data)
    error = message_data.get("error")
    success = bool(message_data.get("success")) and not error
    if run.status not in jobs.PENDING:
        return True  # backup_result got here first; it is the authority
    if not success:
        if backup_replicas.is_replica_run(run):
            backup_moves.refused(db, run, str(error or "agent_error"))
        else:
            _refused(db, run, str(error or "agent_error"))
            host_reply.store_refused(db, run, message_data)
        return True
    if run.action == backup_replicas.run_action(jobs.CONFIGURE):
        backup_replicas.configured(db, run, message_data.get("result"))
    elif run.action == jobs.CONFIGURE:
        _configured(db, run, message_data.get("result"))
    else:
        run.status = jobs.RUNNING
        run.started_at = run.started_at or jobs.now()
    return True


def _configured(db: Session, run: models.BackupRun, reply: Any) -> None:
    """A configure the agent accepted: acknowledge it and keep what the
    reply reports for the host or storage role."""
    run.status = "ok"
    run.finished_at = jobs.now()
    _acknowledge(db, run)
    _dismiss_superseded_configures(db, run)
    _storage_filesystem(db, run, reply)
    role = _parameters(run).get("role")
    if role == jobs.SELF_ROLE:
        _configured_self(db, run, reply)
        return
    if isinstance(reply, dict):
        _configured_version(_policy(db, run), role, reply.get("restate_version"))
    if role == "host" and isinstance(reply, dict):
        host_reply.store(db, _policy(db, run), reply)
    if role != "storage":
        return
    if isinstance(reply, dict):
        jobs.store_storage_abilities(_policy(db, run), reply.get("abilities"))
        _store_audit(_policy(db, run), reply.get("storage_audit"))
        _store_protects(_policy(db, run), reply.get("installed"))
        if backup_replicas.store_tokens(db, _policy(db, run), reply):
            backup_tick.configure_now(db)  # the off-site grant takes the token
        if backup_proxy_cert.store_csr(db, _policy(db, run), reply):
            backup_tick.configure_now(db)  # the certificate goes out now
    _reprotect(db, run)
    _prepare_new_repository(db, run)


def _configured_self(db: Session, run: models.BackupRun, reply: Any) -> None:
    """The storage host's own backup (24.13): one reply for both sides --
    its capture side's hooks, abilities and network shares, its storage
    side's abilities and protect job.  No proxy, so no audit."""
    policy = _policy(db, run)
    if policy is None or not isinstance(reply, dict):
        return
    version = reply.get("restate_version")
    _configured_version(policy, "host", version)
    _configured_version(policy, "storage", version)
    host_reply.store_hooks(policy, reply.get("hooks"))
    host_reply.store_abilities(policy, reply.get("abilities"))
    network_mounts.store_configured(policy, reply.get("network_mounts"))
    jobs.store_storage_abilities(policy, reply.get("storage_abilities"))
    _store_protects(policy, reply.get("installed"))
    if backup_replicas.store_tokens(db, policy, reply):
        backup_tick.configure_now(db)  # the off-site grant takes the token


# --- backup_result --------------------------------------------------------


def _first_error(result: Dict[str, Any]) -> Optional[str]:
    """restate 2.0.0.4+ lists why a run failed in ``errors``; the first is
    the reason (the rest usually follow from it)."""
    errors = result.get("errors")
    if isinstance(errors, list):
        first = next((e for e in errors if isinstance(e, str) and e.strip()), None)
        if first:
            return first
    return None


def snapshot_name(value: str) -> str:
    """The snapshot's own name.  A capture's result names it as
    ``<repository>::<name>``; prune, du and the snapshot listing use the bare
    name, which is also what a restore asks for.  Store the bare name only
    (2026-10-21: the full form made every restore "not a valid snapshot
    name" and kept du's sizes from ever matching)."""
    return value.rsplit("::", 1)[-1]


# The names a restore request accepts (api/backups.py): a reported name goes
# on into commands to OTHER hosts (sign and copy on a storage host, restore on
# a client), so an agent's report is held to the same rule (28.5).
_SNAPSHOT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,254}\Z")


def clean_snapshot_name(name: Any, run: Any = None, quiet=False) -> Optional[str]:
    """``name`` when it is a valid snapshot name, else None (logged unless
    ``quiet``: the caller counts and logs once)."""
    if isinstance(name, str) and _SNAPSHOT_NAME.match(name):
        return name
    if quiet:
        return None
    logger.warning(
        "Backup run %s: refused a reported snapshot name that is not a valid "
        "snapshot name (%r)",
        getattr(run, "id", None),
        str(name)[:80],
    )
    return None


AUDIT_LEVELS = ("error", "warning", "ok")
MAX_AUDIT_FINDINGS = 64


def _store_audit(policy: Optional[models.BackupPolicy], audit: Any) -> None:
    """Keep the storage host's latest audit of this repository: findings
    ``{code, level, params}``, anything else dropped."""
    if policy is None or not isinstance(audit, list):
        return
    clean = []
    for finding in audit[:MAX_AUDIT_FINDINGS]:
        if (
            isinstance(finding, dict)
            and isinstance(finding.get("code"), str)
            and finding.get("level") in AUDIT_LEVELS
        ):
            params = finding.get("params")
            clean.append(
                {
                    "code": finding["code"][:64],
                    "level": finding["level"],
                    "params": params if isinstance(params, dict) else {},
                }
            )
    policy.storage_audit = json.dumps(clean)
    policy.storage_audit_at = jobs.now()


def _status_of(payload: Dict[str, Any], result: Dict[str, Any]) -> str:
    """The run's status: restate's word, or ``interrupted`` when the agent
    says the host restarted under a run that left no result (2026-12-20)."""
    status = payload.get("status")
    if result.get("interrupted") == "host_restarted" and status in (None, "failed"):
        return jobs.INTERRUPTED
    return status if status in jobs.FINAL and status != jobs.INTERRUPTED else "failed"


def _store_outcome(run: models.BackupRun, payload: Dict[str, Any]) -> Dict[str, Any]:
    result = payload.get("result")
    result = result if isinstance(result, dict) else {}
    run.status = _status_of(payload, result)
    run.exit_code = _int(payload.get("exit"))
    if isinstance(payload.get("job"), dict):  # the job file it ran (27.4)
        result = {**result, "job": payload["job"]}
    run.result = json.dumps(result)
    run.started_at = _parse_time(payload.get("started_at")) or run.started_at
    run.finished_at = _parse_time(payload.get("finished_at")) or jobs.now()
    version = payload.get("restate_version")
    run.restate_version = str(version)[:64] if version else None
    if isinstance(result.get("snapshot"), str):
        run.snapshot = clean_snapshot_name(snapshot_name(result["snapshot"]), run)
    message = _first_error(result) or result.get("error") or result.get("message")
    if message:
        run.message = str(message)[:_MESSAGE_LIMIT]
    run.progress = None
    return result


def _upsert_snapshot(
    db: Session, policy: models.BackupPolicy, name: str, fields: Dict[str, Any]
) -> models.BackupSnapshot:
    fields = dict(fields)  # repository_dir: where a capture really wrote it
    told = "repository_dir" in fields
    where = fields.pop("repository_dir", policy.repository_dir)
    row = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.name == name,
        )
        .first()
    )
    if row is None:
        # In the policy's CURRENT repository (NULL = the default one).
        row = models.BackupSnapshot(
            policy_id=policy.id,
            host_id=policy.host_id,
            name=name,
            signed=False,
            repository_dir=where,
        )
        db.add(row)
    elif told:
        row.repository_dir = where
    for key, value in fields.items():
        if value is not None:
            setattr(row, key, value)
    row.seen_at = jobs.now()
    row.gone_at = None
    db.flush()  # a name listed twice must find this row, not insert again
    return row


def _storage_next(
    db: Session,
    policy: models.BackupPolicy,
    action: str,
    record: Optional[Dict[str, Any]] = None,
) -> Optional[models.BackupRun]:
    """Queue ``action`` on the target's storage host, when it can run it."""
    target = (
        db.query(models.BackupTarget)
        .filter(models.BackupTarget.id == policy.target_id)
        .first()
    )
    storage = jobs.storage_host(db, target)
    ready, reason = jobs.equipped(storage)
    if not ready:
        logger.warning(
            "Backup policy %s: no storage-side %s (storage host %s: %s); "
            "the repository is not being maintained",
            policy.id,
            action,
            getattr(target, "storage_host_id", None),
            reason,
        )
        return None
    if not policy.storage_acked_version:
        logger.warning(
            "Backup policy %s: storage host %s has no job files yet; %s waits "
            "for the scheduler to configure it",
            policy.id,
            storage.id,
            action,
        )
        return None
    if jobs.pending(db, policy.id, action, storage.id):
        return None
    return jobs.queue_run(db, policy, storage.id, action, record=record)


def _version_field(role: Optional[str]) -> str:
    return "storage_restate_version" if role == "storage" else "restate_version"


def _configured_version(
    policy: Optional[models.BackupPolicy], role: Optional[str], version: Any
) -> None:
    """The restate a configure reply's job files were written for: recorded
    as it is -- those files already suit it, so nothing is re-sent."""
    if policy is not None and isinstance(version, str) and version:
        setattr(policy, _version_field(role), version[:64])


def _after_capture(
    db: Session, run: models.BackupRun, policy: models.BackupPolicy, result
) -> None:
    _note_version(policy, "restate_version", run.restate_version)
    if run.status not in jobs.GOOD_CAPTURE:
        return
    network_mounts.store_captured(policy, result)
    if result.get("created_repository") is True:
        # The host's first capture made its repository (restate ``create``).
        logger.info(
            "Backup capture %s for policy %s created repository %s on host %s",
            run.id,
            policy.id,
            result.get("repository"),
            run.host_id,
        )
    where = job_files.captured_repository(db, policy, run, result)
    if run.snapshot:
        _upsert_snapshot(
            db,
            policy,
            run.snapshot,
            {
                "created_at": _parse_time(result.get("started_at")) or run.finished_at,
                "bytes": _int(result.get("read_bytes")),
                "new_bytes": _int(result.get("new_bytes")),
                "files": _int(result.get("paths")),
                "repository_dir": where,
            },
        )
    repository = _int(result.get("repository_bytes"))
    if repository is not None and where == policy.repository_dir:
        policy.repository_bytes = repository  # another repository's is not this
    backup_drift.after_capture(db, policy, run)  # Pro+ drift timeline (24.7)
    if run.snapshot and backup_signing.wanted(db, policy) and _sign(db, policy, run):
        return  # protect follows the sign (restate cannot sign protected)
    _protect_or_seal(db, policy)


def _sign(db: Session, policy: models.BackupPolicy, run: models.BackupRun) -> bool:
    """Queue the snapshot's signing on the storage host (Pro+ 24.6)."""
    storage = jobs.storage_host(db, backup_signing.target_of(db, policy))
    if not jobs.equipped(storage)[0] or not policy.storage_acked_version:
        return False
    backup_signing.queue_sign(db, policy, storage.id, run.snapshot)
    return True


def _protect_or_seal(db: Session, policy: models.BackupPolicy) -> None:
    if policy.storage_protects:
        _storage_next(db, policy, "protect")
        return
    _seal_or_prune(db, policy)


def _after_sign(db: Session, run: models.BackupRun, policy, result) -> None:
    """Signed or not, the chain goes on: an unsigned snapshot is still
    protected, sealed and pruned (backup_signing)."""
    backup_signing.record_signed(db, run, policy, result)
    _protect_or_seal(db, policy)


def _seal_or_prune(db: Session, policy: models.BackupPolicy) -> None:
    target = (
        db.query(models.BackupTarget)
        .filter(models.BackupTarget.id == policy.target_id)
        .first()
    )
    sealing = target is not None and (target.seal_mode or "none") != "none"
    _storage_next(db, policy, "seal" if sealing else "prune")


def _after_protect(db: Session, run: models.BackupRun, policy, _result) -> None:
    """Protected (or not): seal and prune follow either way -- an immutable
    snapshot is worth taking even of a repository that is not yet
    append-only -- but a failure is loud: until it is fixed the host can
    still delete its own backups."""
    if run.status != "ok":
        logger.error(
            "Backup policy %s: the storage-side protect ended %s (%s); the "
            "host can still change or remove its finished backups",
            policy.id,
            run.status,
            run.message,
        )
    if _parameters(run).get("chain") is False:
        return  # a re-protect after new job files: no capture to follow up
    _seal_or_prune(db, policy)


def _free_slot(db: Session) -> None:
    """A capture ended: a waiting "Back up now" can take its slot."""
    backup_tick.start_requested(db)


def _after_seal(db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status == "ok":
        _storage_next(db, policy, "prune")
        return
    logger.error(
        "Backup policy %s: the storage-side seal ended %s (%s); prune held back "
        "so no history is deleted before it is immutable",
        policy.id,
        run.status,
        run.message,
    )


def _mark_gone(db: Session, policy, names: List[str]) -> None:
    if not names:
        return
    stamp = jobs.now()
    rows = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.name.in_(names),
        )
        .all()
    )
    for row in rows:
        row.gone_at = row.gone_at or stamp


def _after_prune(db: Session, run: models.BackupRun, policy, result) -> None:
    _note_version(policy, "storage_restate_version", run.restate_version)
    pruned = [n for n in result.get("pruned") or [] if isinstance(n, str)]
    _mark_gone(db, policy, pruned)
    if run.status == "ok":
        _storage_next(db, policy, "du")  # what is left, and what each holds


def _after_repack(db: Session, run: models.BackupRun, policy, result) -> None:
    """Packs rewritten (or stopped part-way: the next repack resumes): the
    repository's size changed, so size it again."""
    _note_version(policy, "storage_restate_version", run.restate_version)
    if run.status in ("ok", "incomplete"):
        logger.info(
            "Backup repack for policy %s: %s packs rewritten, %s removed, %s bytes freed",
            policy.id,
            result.get("packs_rewritten"),
            result.get("packs_removed"),
            result.get("bytes_freed"),
        )
        _storage_next(db, policy, "du")


def _stamp_time(name: str) -> Optional[datetime]:
    """A snapshot's time from its name (``20261103T184011Z``), naive UTC."""
    try:
        return datetime.strptime(name[:16], "%Y%m%dT%H%M%SZ")
    except ValueError:
        return None


def _size_snapshot(db: Session, policy, entry: Dict[str, Any]) -> bool:
    """One du entry's sizes onto that live snapshot of the policy; True when
    the catalog lost it (lab, t14, 2026-11-03: a deleted policy cascaded the
    rows) and du's listing of the repository put it back."""
    sizes = {
        field: _int(entry.get(field))
        for field in ("bytes", "new_bytes", "unique_bytes")
    }
    snapshot = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.name == entry["name"],
            models.BackupSnapshot.gone_at.is_(None),
        )
        .first()
    )
    if snapshot is None:
        name = entry["name"][:255]
        _upsert_snapshot(db, policy, name, dict(sizes, created_at=_stamp_time(name)))
        return True
    for field, value in sizes.items():
        if value is not None:
            setattr(snapshot, field, value)
    return False


def _after_du(db: Session, run: models.BackupRun, policy, result) -> None:
    """The repository's size on the storage host and, per snapshot, its
    size, what it added, and what dropping it alone would free."""
    if run.status != "ok":
        return
    usage = result.get("du") if isinstance(result.get("du"), dict) else {}
    total = _int(usage.get("bytes"))
    if total is not None:
        policy.repository_bytes = total
    added = False
    for entry in _named(usage.get("snapshots")):  # every entry, never stop early
        added = _size_snapshot(db, policy, entry) or added
    if added and jobs.storage_lists_signatures(policy):
        _storage_next(db, policy, jobs.SIGNATURES)  # their signatures too
    # du lists every snapshot in the repository, so one it does not list is
    # gone.  The prune's own "pruned" list was the only other source, and a
    # prune whose result never arrived left its snapshots "live" forever --
    # the lab's retention preview counted two that storage no longer held
    # (lab, t14, 2026-11-02).
    if isinstance(usage.get("snapshots"), list):
        _retire_missing(db, policy, {e["name"] for e in _named(usage["snapshots"])})
    # The nightly chain is done: copy what is new off-site (27.3).
    backup_replicas.after_source_chain(db, policy)


def _named(entries: Any) -> List[Dict[str, Any]]:
    """Snapshot entries as dicts with a ``name``; bare strings are names."""
    out = []
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, str):
            out.append({"name": entry})
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
            out.append(entry)
    return out


def _refresh(
    db: Session, policy, entries: List[Dict[str, Any]], sizes: bool = False
) -> None:
    """The CURRENT repository holds exactly ``entries``: upsert them, retire
    the rest of ITS snapshots -- never those of the repository before an
    encrypted one, which this listing does not cover."""
    present = set()
    refused = 0
    for entry in entries:
        if clean_snapshot_name(entry["name"], quiet=True) is None:
            refused += 1
            continue
        present.add(entry["name"])
        fields = {"created_at": _parse_time(entry.get("time") or entry.get("at"))}
        if sizes:
            fields.update(
                bytes=_int(entry.get("bytes")),
                unique_bytes=_int(entry.get("unique_bytes")),
                new_bytes=_int(entry.get("new_bytes")),
            )
        _upsert_snapshot(db, policy, entry["name"][:255], fields)
    if refused:
        logger.warning(
            "Backup policy %s: refused %d reported snapshot name(s) that are not "
            "valid snapshot names",
            policy.id,
            refused,
        )
    _retire_missing(db, policy, present)


def _retire_missing(db: Session, policy, present: set) -> None:
    """Mark gone every snapshot of the CURRENT repository not in
    ``present`` -- never those of the repository before an encrypted one."""
    stamp = jobs.now()
    in_current = (
        models.BackupSnapshot.repository_dir.is_(None)
        if policy.repository_dir is None
        else models.BackupSnapshot.repository_dir == policy.repository_dir
    )
    for row in (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.gone_at.is_(None),
            in_current,
        )
        .all()
    ):
        if row.name not in present:
            row.gone_at = stamp


def _after_snapshots(db: Session, run: models.BackupRun, policy, result) -> None:
    if run.status == "ok":
        _refresh(db, policy, _named(result.get("snapshots")), sizes=False)


def _after_estimate(_db: Session, run: models.BackupRun, policy, result) -> None:
    if run.status == "ok" and _int(result.get("bytes")) is not None:
        policy.estimate_bytes = _int(result.get("bytes"))
        policy.estimate_dirs = json.dumps(first_fit.largest_dirs(result.get("by_dir")))


def _after_verify(_db: Session, run: models.BackupRun, policy, _result) -> None:
    """A host's full-read check (Pro+ scheduled verification)."""
    _note_version(policy, "restate_version", run.restate_version)
    if run.status == jobs.INTERRUPTED:
        logger.warning(
            "Backup policy %s: full-read verification on host %s was cut short "
            "by a restart; it runs again in %s",
            policy.id,
            run.host_id,
            backup_tick.BUSY_RETRY,
        )
    elif run.status != "ok":
        logger.error(
            "Backup policy %s: full-read verification ended %s on host %s: %s",
            policy.id,
            run.status,
            run.host_id,
            run.message,
        )


def _after_check(db: Session, run: models.BackupRun, policy, _result) -> None:
    _note_version(policy, "storage_restate_version", run.restate_version)
    if run.status not in ("ok",):
        backup_rekey.note_stale_sums(run, policy, db)
        logger.error(
            "Backup policy %s: repository check ended %s on host %s",
            policy.id,
            run.status,
            run.host_id,
        )


def _after_prepare(db: Session, run: models.BackupRun, _policy_row, _result) -> None:
    """The export exists now: the host's job files, held for it
    (``jobs.awaiting_prepare``), go out at once."""
    if run.status == "ok":
        backup_tick.configure_now(db)


_AFTER = {
    **backup_recovery_hooks.AFTER,  # clone, restore elsewhere, drill (27.2)
    **backup_rekey.AFTER,  # a repository moved onto its post-quantum key (28.18)
    **backup_key_host_runs.AFTER,  # reads on the tenant's key host (28.5)
    "diff": backup_drift.after_diff,
    "prepare": _after_prepare,
    "sign": _after_sign,
    "verify": _after_verify,
    "capture": _after_capture,
    "seal": _after_seal,
    "prune": _after_prune,
    "snapshots": _after_snapshots,
    jobs.SIGNATURES: backup_signing.record_listing,
    "estimate": _after_estimate,
    "check": _after_check,
    "du": _after_du,
    "repack": _after_repack,
    "protect": _after_protect,
}


def record_result(
    db: Session, host_id: Any, payload: Dict[str, Any]
) -> Optional[models.BackupRun]:
    """Store one ``backup_result`` and queue what follows it.  None when it
    answers no run of this host's (logged).  The caller commits."""
    run = _run_by_id(db, payload.get("run_id"))
    if run is None and backup_gone_runs.record_result(db, host_id, payload):
        return None  # a repository listing or removal (28.24)
    if run is None or str(run.host_id) != str(host_id):
        logger.warning(
            "backup_result from host %s for unknown run %s (action %s) ignored",
            host_id,
            payload.get("run_id"),
            payload.get("action"),
        )
        return None
    if run.status not in jobs.PENDING:
        logger.info("backup_result for finished run %s ignored (repeat)", run.id)
        return run
    result = _store_outcome(run, payload)
    if backup_replicas.is_replica_run(run):
        if backup_moves.after(db, run, result):  # a copy's or a move's
            backup_tick.configure_now(db)  # a move switched: tell everyone now
        return run
    policy = _policy(db, run)
    if "storage_audit" in payload and str(run.host_id) != str(
        getattr(policy, "host_id", None)
    ):
        _store_audit(policy, payload.get("storage_audit"))
        # What is on the target now: left repositories stop counting (27.4).
        pool_usage.reconcile_listing(db, run, policy, payload.get("storage_entries"))
    after = _AFTER.get(run.action)
    if policy is not None and after is not None:
        after(db, run, policy, result)
    if run.action == "capture":
        _free_slot(db)
    if run.status in ("failed", "untrusted"):
        logger.error(
            "Backup %s for policy %s ended %s (exit %s): %s",
            run.action,
            run.policy_id,
            run.status,
            run.exit_code,
            run.message,
        )
    return run


def _audit_policy(db: Session, raw_id: Any):
    """``(policy id, policy, its target)`` an audit names; Nones for none."""
    try:
        policy_id = uuid.UUID(str(raw_id))
    except (TypeError, ValueError):
        return None, None, None
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.id == policy_id)
        .first()
    )
    if policy is None:
        return policy_id, None, None
    target = (
        db.query(models.BackupTarget)
        .filter(models.BackupTarget.id == policy.target_id)
        .first()
    )
    return policy_id, policy, target


def record_storage_audit(db: Session, host_id: Any, payload: Dict[str, Any]) -> bool:
    """A storage host's audit sent outside any job -- at agent start, daily,
    and on Request Host Data -- so a check fixed since the last job (a new
    agent, or a repair made by hand) reaches the UI.  Kept only from the
    policy's own storage host: a backed-up host cannot speak for storage.
    The same message carries the sender's restate version, from the storage
    host or (version only) the backed-up host; a changed one re-sends the
    job files.  False (logged) from any other host.  The caller commits."""
    policy_id, policy, target = _audit_policy(db, payload.get("policy_id"))
    if policy_id and backup_moves.is_quiet_audit(db, policy_id, host_id):
        return True  # a copy's, or a moved host's old storage: nothing to keep
    is_storage = target is not None and str(target.storage_host_id) == str(host_id)
    is_host = policy is not None and str(policy.host_id) == str(host_id)
    version = payload.get("restate_version")
    version = version[:64] if isinstance(version, str) and version else None
    # The backed-up host may report its restate version, never an audit.
    if not (is_storage or (is_host and version)):
        logger.warning(
            "storage audit from host %s for policy %s ignored: not that "
            "policy's host or storage host (or no such policy)",
            host_id,
            payload.get("policy_id"),
        )
        return False
    if version:
        # A changed restate re-sends the job files (they were written for
        # the old one); this reaches hosts whose runs never got to restate.
        _note_version(
            policy, _version_field("storage" if is_storage else "host"), version
        )
    if is_storage and "storage_audit" in payload:
        _store_audit(policy, payload.get("storage_audit"))
        backup_proxy.resend_if_down(db, policy, payload.get("storage_audit"))
    return True


_PROGRESS_KEYS = ("phase", "paths", "read_bytes", "new_bytes", "total_bytes",
                  "hook", "at")  # fmt: skip


def record_progress(
    db: Session, host_id: Any, payload: Dict[str, Any]
) -> Optional[models.BackupRun]:
    """Keep the latest progress line on its run.  The caller commits."""
    run = _run_by_id(db, payload.get("run_id"))
    if run is None or str(run.host_id) != str(host_id):
        return None
    if run.status not in jobs.PENDING:
        return run
    progress = payload.get("progress")
    source = progress if isinstance(progress, dict) else payload
    keep = {key: source.get(key) for key in _PROGRESS_KEYS}
    keep["action"] = payload.get("action")
    keep["heard_at"] = jobs.now().isoformat()  # server clock: see fail_stuck
    run.progress = json.dumps(keep)
    # The restate this run uses (the policy's changes only at the result).
    if payload.get("restate_version"):
        run.restate_version = str(payload["restate_version"])[:64]
    run.status = jobs.RUNNING
    run.started_at = run.started_at or jobs.now()
    return run
