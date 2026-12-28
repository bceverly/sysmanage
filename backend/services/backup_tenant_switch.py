# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Moving a repository onto the tenant's own key in place (ROADMAP 28.5;
decided by Bryan 2026-12-27).

A copy-then-switch move (backup_moves) keeps the repository's key: the copy
is the same files, sealed to the same keys SysManage holds.  Switching it to
the tenant's key is a SEPARATE step an administrator confirms, through the
existing rekey (backup_rekey) instead of a fresh repository:

1. ``switch``: the Pro+ backup engine points the policy at the tenant's
   PUBLIC key in the SAME repository (``tenant_key_in_place``): every new
   file is sealed to it from the next capture on.  The keys SysManage held
   stay on the policy, so the rekey can still read the older files;
2. the host's Encryption panel then shows the rekey as for any move onto a
   post-quantum key: preview (files, bytes, ages), start (with what the
   off-site cloud copy will cost, confirmed), the storage host's apply;
3. the read-back runs on the tenant's KEY HOST with the tenant's key alone
   (backup_key_host): any file still sealed to an older key fails it;
4. the undo journal is dropped on the administrator's word, and the keys
   SysManage held are retired: no restore asks for them again.

restate rekeys onto post-quantum keys only, so this is offered where the
tenant's key is a post-quantum one and the repository's files are sealed
with keys SysManage holds: OpenPGP ones (restate 5.5 rekey), or SysManage's
own post-quantum key, which ``rekey --rewrap`` (restate
6.0.0.15) moves where the host,
its storage host's restate and its restate-proxy all take it
(backup_tenant_rewrap; until then ``restate_too_old_for_rewrap``).  An
OpenPGP tenant key still starts a fresh repository (backup_tenant_key).  A
switch waits while an earlier rekey's undo journal is kept: an undo
restores the oldest entry the proxy's journal holds.

While a move is under way the policy is never switched (its copy would no
longer match), and once moved a policy that can be switched in place waits
for that confirmation instead of starting a fresh repository.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.services import backup_moves as moves
from backend.services import backup_proxy as proxy
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tenant_rewrap as rewrap

logger = logging.getLogger(__name__)

ENGINE_HOOK = "tenant_key_in_place"
MOVED = (moves.SWITCHED, moves.RETIRING, moves.RETIRED)
HOST_ABILITY = "rekey"
STORAGE_ABILITY = "rekey_undo"


class SwitchRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def moved(db: Session, policy: models.BackupPolicy) -> bool:
    row = moves.latest(db, policy)
    return row is not None and row.status in MOVED


def _static(db: Session, policy: models.BackupPolicy) -> Optional[str]:
    """What the repository and the tenant's key themselves rule out."""
    if getattr(policy, "server_preset", False):
        return "server"
    if getattr(policy, "tenant_keyed", False):
        return "already"
    key = tenant_key.current(db)
    if key is None:
        return "no_key"
    if key.key_kind != backup_key_kinds.POST_QUANTUM:
        return "key_not_post_quantum"
    if not jobs.encrypted(policy) or not policy.encrypt_key_ref:
        return "not_encrypted"
    if policy.encrypt_fingerprint == key.fingerprint:
        return "already"
    # A post-quantum repository moves by ``rekey --rewrap`` (restate
    # 6.0.0.15); whether every machine takes it is unavailable()'s question.
    return None


def _engine():
    eng = tenant_key.engine()
    return eng if eng is not None and hasattr(eng, ENGINE_HOOK) else None


def unavailable(db: Session, policy: models.BackupPolicy) -> Optional[str]:
    """Why the policy cannot be switched in place now (a code), or None."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_key_host as key_host  # noqa: PLC0415

    if not tenant_key.applies():
        return "not_available"
    why = _static(db, policy)
    if why is not None:
        return why
    if moves.under_way(db, policy):
        return "moving"
    if _engine() is None:
        return "no_engine"
    if HOST_ABILITY not in jobs.abilities(policy):
        return "host_restate"
    if not proxy.uses_proxy(jobs.target_of(db, policy)):
        return "no_proxy"
    if STORAGE_ABILITY not in jobs.storage_abilities(policy):
        return "storage_restate"
    why = rewrap.refusal(policy, _engine())
    if why is not None:
        return why
    if rewrap.stale_journal(policy):
        return rewrap.JOURNAL_PENDING  # an undo would restore the older move's
    if key_host.reason(db, "verify") is not None:
        return "key_host"  # only it can read the moved repository back
    return None


def holds(db: Session, policy: models.BackupPolicy) -> bool:
    """backup_tenant_key.encrypt_first leaves this policy as it is: a move of
    it is under way, or it was moved and can be switched in place (that
    waits for an administrator's confirmation; a post-quantum repository
    only once every machine takes ``rekey --rewrap``)."""
    if not getattr(policy, "id", None):
        return False
    if moves.under_way(db, policy):
        return True
    if not moved(db, policy) or _static(db, policy) is not None:
        return False
    # A post-quantum repository waits only where the rewrap can run now;
    # elsewhere it starts afresh on the tenant's key, as it did before
    # restate 6.0.0.15.
    return rewrap.refusal(policy, _engine()) is None


def offers(db: Session) -> List[Dict[str, Any]]:
    """The moved hosts still on keys SysManage holds, for the tenant key
    card: each with why it cannot be switched yet (None: it can)."""
    out = []
    for policy in tenant_key.waiting_policies(db):
        if not moved(db, policy):
            continue
        host = db.get(models.Host, policy.host_id)
        out.append({"host_id": str(policy.host_id),
                    "fqdn": getattr(host, "fqdn", None),
                    "reason": unavailable(db, policy),
                    # Sealed to SysManage's post-quantum key: a rewrap.
                    "rewrap": rewrap.pq_repository(policy),
                    "rewrap_version": rewrap.RESTATE_REWRAP_VERSION})  # fmt: skip
    return out


def switch(db: Session, policy: models.BackupPolicy, who: str) -> None:
    """Point the policy at the tenant's key in its own repository.  The
    caller audits and commits; the rekey follows from the host's panel."""
    why = unavailable(db, policy)
    if why is not None:
        raise SwitchRefused(why)
    host = db.get(models.Host, policy.host_id)
    key = tenant_key.current(db)
    assert key is not None and host is not None  # unavailable() checked both
    extra = {"rewrap": True} if rewrap.pq_repository(policy) else {}
    try:
        _engine().tenant_key_in_place(
            db, policy, host,
            {"public_key": key.public_key, "fingerprint": key.fingerprint,
             "kind": key.key_kind},
            **extra,
        )  # fmt: skip
    except Exception as refused:  # pylint: disable=broad-except
        logger.exception("Host %s stays on its current key: %s", host.id, refused)
        raise SwitchRefused("engine") from refused
    policy.tenant_switch_at = _now()  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    policy.rekey_requested_at = None  # type: ignore[assignment]  # the rekey starts afresh
    policy.rekey_checked_at = None  # type: ignore[assignment]
    policy.rekey_undo_dropped_at = None  # type: ignore[assignment]
    logger.info("Host %s's repository now takes new files on the tenant's key %s; "
                "its older files move by the rekey", host.id, key.fingerprint)  # fmt: skip


def queue_check(db: Session, policy: models.BackupPolicy, stored_action: str) -> None:
    """The rekey's read-back, on the key host with the tenant's key alone.
    When the key host cannot run it now, a failed read-back says why (start
    the rekey again once it can)."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_key_host as key_host  # noqa: PLC0415
    from backend.services import backup_key_host_ops as ops  # noqa: PLC0415

    try:
        ops.verify(db, policy, stored_action, alone=True)
    except key_host.KeyHostRefused as refused:
        run = models.BackupRun(
            policy_id=policy.id, host_id=policy.host_id, action=stored_action,
            status="failed", queued_at=jobs.now(), finished_at=jobs.now(),
            requested_by=jobs.SYSTEM_ACTOR, message=refused.detail[:1000],
            parameters="{}",
        )  # fmt: skip
        db.add(run)
        db.flush()
        logger.error("Backup policy %s: the read-back on the tenant's key could not "
                     "start: %s", policy.id, refused.code)  # fmt: skip


def retire_old_keys(db: Session, policy: models.BackupPolicy) -> int:
    """Once the undo journal is gone, no file of the repository needs the keys
    SysManage held: they are retired, so no restore asks for them again.
    (Their copies in OpenBAO stay until an administrator removes them: an
    off-site copy made before the move may still need them.)"""
    if getattr(policy, "tenant_switch_at", None) is None:
        return 0
    now = _now()
    count = 0
    for row in db.query(models.BackupPolicyKey).filter(
        models.BackupPolicyKey.policy_id == policy.id,
        models.BackupPolicyKey.retired_at.is_(None),
        models.BackupPolicyKey.key_ref.isnot(None),
    ):
        row.retired_at = now
        count += 1
    logger.info("Backup policy %s: %d keys SysManage held retired after the move "
                "onto the tenant's key", policy.id, count)  # fmt: skip
    return count
