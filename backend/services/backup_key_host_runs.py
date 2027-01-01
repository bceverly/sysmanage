# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Reads of a tenant-keyed repository on the tenant's key host (ROADMAP
28.5; the design is in backup_key_host).

Each read is two runs:

1. ``kh_grant`` on the repository's STORAGE host: a restate-proxy grant for
   the client ``kh-<this run's id>`` -- read only, one session, for a few
   hours, that one snapshot (all of the repository for a verification).
   Only the token's SHA-256 is sent; the token waits on this run's stored
   record (never sent anywhere else) and is struck from it as soon as the
   grant has answered.
2. The read on the KEY host, filed under the backed-up host's policy with
   the action the page already knows (``list``, ``restore``, ``verify``; a
   drill is ``kh_drill``), so browsing, the restore dialog, the run list and
   restore readiness read it as they read any other.  It is held -- stored,
   not sent -- until the grant is written, then sent with the token; what is
   stored never holds the token.

The key host's agent reads through the grant with the secret key installed
there.  While a repository moved onto the tenant's key in place still holds
files on the keys SysManage held (before its rekey's undo journal is
dropped), the read also takes those keys, released for that one run as for
any restore (``needs_key``).
"""

import hashlib
import json
import logging
import secrets
from datetime import timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_proxy as proxy
from backend.services import config_mgmt_dispatch
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

GRANT = "kh_grant"  # stored action of the storage host's grant
AGENT_GRANT = "key_host_grant"
AGENT_ACTION = "key_host"
DRILL = "kh_drill"
CLIENT_PREFIX = "kh-"
GRANT_HOURS = 6
# A held read whose grant never answered (storage host offline) fails after this.
GRANT_WAIT = timedelta(hours=2)


def client(grant_run_id: Any) -> str:
    return CLIENT_PREFIX + str(grant_run_id)


def _params(run: models.BackupRun) -> Dict[str, Any]:
    try:
        value = json.loads(str(run.parameters or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def needs_old_keys(policy: models.BackupPolicy) -> bool:
    """A repository moved onto the tenant's key in place still holds files
    sealed to keys SysManage holds until its rekey's undo journal is gone."""
    return bool(
        getattr(policy, "tenant_switch_at", None)
        and getattr(policy, "rekey_undo_dropped_at", None) is None
        and policy.encrypt_key_ref is None
    )


def queue(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    keyhost: models.Host,
    stored_action: str,
    request: Dict[str, Any],
    actor: str,
    snapshot: Optional[str] = None,
) -> models.BackupRun:
    """The held read on the key host and the storage host's grant for it;
    returns the read (the run the page follows)."""
    target = jobs.target_of(db, policy)
    storage = jobs.storage_host(db, target) if target is not None else None
    if storage is None:
        raise key_host.refuse(db, "storage_restate")
    held = models.BackupRun(
        policy_id=policy.id, host_id=keyhost.id, action=stored_action,
        status=jobs.QUEUED, queued_at=jobs.now(), requested_by=actor,
    )  # fmt: skip
    db.add(held)
    db.flush()
    sent = {"run_id": str(held.id), "policy_id": str(policy.id),
            "action": AGENT_ACTION, **request}  # fmt: skip
    if snapshot:
        sent["snapshot"] = snapshot
    held.parameters = json.dumps({**sent, "key_host_fqdn": keyhost.fqdn})  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    token = "rsp_" + secrets.token_urlsafe(32)
    grant: Dict[str, Any] = {
        "policy_id": str(policy.id), "action": AGENT_GRANT, "hours": GRANT_HOURS,
        "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
    }  # fmt: skip
    if snapshot:
        grant["snapshot"] = snapshot
    jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, GRANT, CommandType.BACKUP_RUN, grant, actor,
        record={"held_run_id": str(held.id), "token": token},
    )  # fmt: skip
    logger.info("Backup policy %s: %s on key host %s waits for the storage host's "
                "grant", policy.id, stored_action, keyhost.id)  # fmt: skip
    return held


def _strike_token(run: models.BackupRun) -> Optional[str]:
    params = _params(run)
    token = params.pop("token", None)
    run.parameters = json.dumps(params)  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    return token if isinstance(token, str) else None


def _fail(run: models.BackupRun, message: str) -> None:
    run.status = "failed"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    run.message = message[:1000]  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    run.finished_at = jobs.now()  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime


def _send(db: Session, held: models.BackupRun, grant: models.BackupRun,
          token: str, policy: models.BackupPolicy) -> None:  # fmt: skip
    target = jobs.target_of(db, policy)
    if target is None:
        _fail(held, _("This backup has no storage target any more"))
        return
    params = _params(held)
    params.pop("key_host_fqdn", None)
    params.update({
        "grant_run_id": str(grant.id),
        "proxy": {"url": f"{proxy.base_url(target)}/v1/{client(grant.id)}",
                  **proxy.trust(target)},
        "token": token,
    })  # fmt: skip
    held.command_id = config_mgmt_dispatch.queue_command(  # type: ignore[assignment]  # classic Column attribute; a str at runtime
        db, held.host_id, CommandType.BACKUP_RUN, params
    )


def after_grant(db: Session, run: models.BackupRun, policy, _result) -> None:
    """The grant answered: send the held read with the token, or fail it."""
    record = _params(run)
    token = _strike_token(run)
    held = db.get(models.BackupRun, jobs.as_uuid(record.get("held_run_id")))
    if held is None or held.status not in jobs.PENDING or held.command_id:
        return
    if run.status != "ok" or not token:
        _fail(held, _("The storage host did not grant the key host a read: %(why)s")
              % {"why": run.message or run.status})  # fmt: skip
        return
    _send(db, held, run, token, policy)


def expire(db: Session) -> int:
    """Held reads whose grant never came: failed, and their token struck."""
    cutoff = jobs.now() - GRANT_WAIT
    grants = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.action == GRANT,
            models.BackupRun.status.in_(jobs.PENDING),
            models.BackupRun.queued_at < cutoff,  # type: ignore[arg-type]  # a SQL expression at runtime, not a bool
        )
        .all()
    )
    for grant in grants:
        _strike_token(grant)
        _fail(grant, _("The storage host did not answer in time"))
        held = db.get(models.BackupRun, jobs.as_uuid(_params(grant).get("held_run_id")))
        if held is not None and held.status in jobs.PENDING and not held.command_id:
            _fail(held, _("The storage host did not grant the key host a read in time"))
    return len(grants)


def after_drill(_db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status == "ok":
        logger.info("Backup policy %s: restore drill on the key host passed",
                    policy.id)  # fmt: skip
    else:
        logger.error("Backup policy %s: restore drill on the key host ended %s: %s",
                     policy.id, run.status, run.message)  # fmt: skip


AFTER = {
    GRANT: after_grant,
    key_host.CHECK: key_host.after_check,
    DRILL: after_drill,
}
