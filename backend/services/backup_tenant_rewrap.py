# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A post-quantum repository moved onto the tenant's own post-quantum key in
place (ROADMAP 28.5; restate 6.0.0.15 ``rekey --rewrap``).

Before ``rekey --rewrap`` (restate 6.0.0.15, the release
after 6.0.0.12) a rekey moved only OpenPGP-sealed files: a file
already sealed to SysManage's post-quantum key counted as done, so such a
repository could only start afresh on the tenant's key
(backup_tenant_switch refused ``repository_post_quantum``).  ``rekey
--rewrap`` reopens each header sealed to keys other than exactly the new
one with the old secret (``--decrypt-with``) and makes it again for the new
key; the file key, the salt and the data are untouched, and OpenPGP files
move in the same run.  The flow is the existing switch and rekey
(backup_tenant_switch, backup_rekey); this module holds what the rewrap
adds:

* the gate: the host's restate (``rekey_rewrap`` host ability) and the
  storage host's restate AND restate-proxy (storage ability, which the
  agent reports only when both say so) take it, and the Pro+ engine knows
  the in-place switch of a post-quantum repository (``TENANT_KEY_REWRAP``).
  Otherwise the switch is refused with ``restate_too_old_for_rewrap`` (or
  ``engine_too_old_for_rewrap``), each with its translated reason.
* the old secret: the rekey's ``needs_key`` releases every key the policy
  held and has not retired (backup_key_release, backup_keys_read), and so
  SysManage's post-quantum secret, read from OpenBAO for that one run and
  never stored anywhere else.
* the stale-journal guard: restate-proxy keeps ONE undo journal per client,
  and ``rekey --undo`` restores the OLDEST entry it holds.  A switch while an
  earlier rekey of the repository still keeps its journal would make an undo
  put back the older keys, so the switch waits until that journal is
  dropped (``undo_journal_pending``).
* the done test: after the key host read the repository back with the
  tenant's key alone, a keyless ``du`` on the storage host must report every
  file post-quantum, none unreadable, and its ``keys`` must name the
  tenant's key id ONLY (SysManage holds no secret of the tenant's, so this
  is how the move is proven; a file sealed to both keys would read back
  with either), then a ``check --metadata-only`` there must pass.  Only
  then is the read-back marked good and the administrator asked to drop the
  undo journal; until the drop, the undo stays possible (by hand, the
  runbook's ``restate rekey --undo``).
"""

import json
import logging
from typing import Any, Dict, Optional, Set

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

ABILITY = "rekey_rewrap"  # host and storage ability
# The restate release that ships ``rekey --rewrap`` and lists the keys in
# ``du --json`` (6.0.0.15, 2026-12-28).  Only said in messages: the feature
# report (``rekey_rewrap``) is the gate.
RESTATE_REWRAP_VERSION = "6.0.0.15"
ENGINE_FLAG = "TENANT_KEY_REWRAP"  # backup_engine switches a PQ repository
CONFIRM_DU = "rekey_du"  # stored action; the storage host's ``du``
CONFIRM_CHECK = "rekey_meta"  # stored action; its metadata-only ``check``
ACTIONS = (CONFIRM_DU, CONFIRM_CHECK)
RESTATE_TOO_OLD = "restate_too_old_for_rewrap"
ENGINE_TOO_OLD = "engine_too_old_for_rewrap"
JOURNAL_PENDING = "undo_journal_pending"
POST_QUANTUM = "post-quantum"
_MESSAGE_LIMIT = 1000


def host_ready(policy: models.BackupPolicy) -> bool:
    return ABILITY in jobs.abilities(policy)


def storage_ready(policy: models.BackupPolicy) -> bool:
    return ABILITY in jobs.storage_abilities(policy)


def ready(policy: models.BackupPolicy) -> bool:
    """The host's restate and the storage host's restate and restate-proxy
    all take ``rekey --rewrap``."""
    return host_ready(policy) and storage_ready(policy)


def engine_ready(engine: Any) -> bool:
    return engine is not None and getattr(engine, ENGINE_FLAG, False) is True


def pq_repository(policy: models.BackupPolicy) -> bool:
    """The repository's files are sealed to a post-quantum key now."""
    return backup_key_kinds.is_pq_public(getattr(policy, "encrypt_public_key", None))


def refusal(policy: models.BackupPolicy, engine: Any) -> Optional[str]:
    """Why a post-quantum repository cannot be switched in place yet (a
    code), or None; None for any other repository (not a rewrap)."""
    if not pq_repository(policy):
        return None
    if not ready(policy):
        return RESTATE_TOO_OLD
    if not engine_ready(engine):
        return ENGINE_TOO_OLD
    return None


def wanted(policy: models.BackupPolicy) -> bool:
    """The rekey of a repository switched onto the tenant's key runs with
    ``--rewrap`` wherever every machine takes it: files sealed to
    SysManage's post-quantum key move too, and OpenPGP ones as before."""
    return getattr(policy, "tenant_switch_at", None) is not None and ready(policy)


def stale_journal(policy: models.BackupPolicy) -> bool:
    """An earlier rekey of the repository was started and its undo journal
    was never dropped: the proxy's journal still holds its entries."""
    return (
        getattr(policy, "rekey_requested_at", None) is not None
        and getattr(policy, "rekey_undo_dropped_at", None) is None
    )


# --- the done test ----------------------------------------------------------


def _usage(result: Any) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    usage = result.get("du")
    return usage if isinstance(usage, dict) else result


def _key_id(entry: Any) -> Optional[str]:
    if isinstance(entry, dict):
        entry = entry.get("id") or entry.get("key_id")
    if not isinstance(entry, str) or not entry.strip():
        return None
    return entry.strip().upper()


def key_ids(result: Any) -> Optional[Set[str]]:
    """The key ids restate's ``du --json`` says the files are sealed to, or
    None when it lists none (a restate before 6.0.0.15)."""
    found = _usage(result).get("keys")
    if not isinstance(found, list):
        return None
    ids = {_key_id(entry) for entry in found}
    return {key for key in ids if key}


def unproven(result: Any, key_id: Optional[str]) -> Optional[str]:
    """Why a du does not prove the move onto ``key_id`` (a code), or None:
    every file post-quantum, none unreadable, and only that key named."""
    usage = _usage(result)
    if usage.get("wrapping") != POST_QUANTUM or usage.get("unreadable_files") != 0:
        return "wrapping"
    ids = key_ids(result)
    if ids is None:
        return "no_keys"
    if not key_id or ids != {key_id.upper()}:
        return "keys"
    return None


def unproven_text(code: str) -> str:
    texts = {
        "wrapping": lambda: _(
            "Not every file of the repository is sealed to a post-quantum key "
            "and readable, so its undo journal is kept"
        ),
        "no_keys": lambda: _(
            "The storage host's restate did not list the keys the repository is "
            "sealed to; upgrade it to %(version)s or later"
        )
        % {"version": RESTATE_REWRAP_VERSION},
    }
    found = texts.get(code)
    if found is not None:
        return found()
    return _(
        "The repository still names keys other than your backup key, so its "
        "undo journal is kept"
    )


def _key_id_of(policy: models.BackupPolicy) -> Optional[str]:
    return backup_key_kinds.pq_key_id(getattr(policy, "encrypt_public_key", None))


def _storage(db: Session, policy: models.BackupPolicy) -> Optional[models.Host]:
    target = jobs.target_of(db, policy)
    return jobs.storage_host(db, target) if target is not None else None


def _fail(db: Session, policy: models.BackupPolicy, action: str, message: str) -> None:
    run = models.BackupRun(
        policy_id=policy.id, host_id=policy.host_id, action=action,
        status="failed", queued_at=jobs.now(), finished_at=jobs.now(),
        requested_by=jobs.SYSTEM_ACTOR, message=message[:_MESSAGE_LIMIT],
        parameters="{}",
    )  # fmt: skip
    db.add(run)
    db.flush()


def _queue(db: Session, policy: models.BackupPolicy, action: str, agent: str) -> bool:
    storage = _storage(db, policy)
    if storage is None:
        _fail(db, policy, action,
              _("This backup has no storage host to confirm the move on"))  # fmt: skip
        logger.error("Backup policy %s: no storage host to confirm the move onto "
                     "the tenant's key", policy.id)  # fmt: skip
        return False
    jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, action, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": agent}, jobs.SYSTEM_ACTOR,
    )  # fmt: skip
    return True


def queue_confirm(db: Session, policy: models.BackupPolicy) -> bool:
    """After a good read-back on the key host: the storage host's keyless du
    (then its metadata-only check)."""
    return _queue(db, policy, CONFIRM_DU, "du")


def _mark_checked(policy: models.BackupPolicy) -> None:
    policy.rekey_checked_at = jobs.now()  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    # the rekey leaves the grant
    policy.config_version += 1  # type: ignore[assignment]  # classic Column attribute; an int at runtime


def after_du(db: Session, run: models.BackupRun, policy, result) -> None:
    if run.status != "ok":
        logger.error("Backup policy %s: the du confirming the move onto the "
                     "tenant's key ended %s: %s", policy.id, run.status,
                     run.message)  # fmt: skip
        return
    why = unproven(result, _key_id_of(policy))
    if why is not None:
        # never a silent half move
        run.status = "failed"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
        run.message = unproven_text(why)[:_MESSAGE_LIMIT]  # type: ignore[assignment]  # classic Column attribute; a str at runtime
        logger.error("Backup policy %s: the move onto the tenant's key is not "
                     "proven (%s; keys %s)", policy.id, why,
                     sorted(key_ids(result) or []))  # fmt: skip
        return
    _queue(db, policy, CONFIRM_CHECK, "check")


def after_check(_db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status != "ok":
        logger.error("Backup policy %s: the metadata check after the move onto "
                     "the tenant's key ended %s: %s", policy.id, run.status,
                     run.message)  # fmt: skip
        return
    _mark_checked(policy)
    logger.info("Backup policy %s: every file is sealed to the tenant's key "
                "alone, and the repository is whole", policy.id)  # fmt: skip


AFTER = {CONFIRM_DU: after_du, CONFIRM_CHECK: after_check}


def _latest(
    db: Session, policy: models.BackupPolicy, since, actions=ACTIONS
) -> Optional[models.BackupRun]:
    if since is None:
        return None
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action.in_(actions),
            models.BackupRun.queued_at >= since,
        )
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def phase(db: Session, policy: models.BackupPolicy, checking: str, failed: str
          ) -> Optional[str]:  # fmt: skip
    """While the move is being confirmed: ``checking`` or ``failed`` (the
    caller's phase names); None when no confirmation was asked for."""
    run = _latest(db, policy, getattr(policy, "rekey_requested_at", None))
    if run is None:
        return None
    if run.status in jobs.PENDING or run.status == "ok":
        return checking  # the check follows a good du; a good check marks it
    return failed


def view(db: Session, policy: models.BackupPolicy) -> Optional[Dict[str, Any]]:
    """The confirmation's latest run, for the Encryption panel."""
    run = _latest(db, policy, getattr(policy, "rekey_requested_at", None))
    if run is None:
        return None
    du = _latest(db, policy, policy.rekey_requested_at, (CONFIRM_DU,))
    try:
        result = json.loads(str(du.result)) if du is not None and du.result else {}
    except (TypeError, ValueError):
        result = {}
    usage = _usage(result)
    return {
        "step": "du" if run.action == CONFIRM_DU else "check",
        "status": run.status,
        "message": run.message,
        "keys": sorted(key_ids(result) or []),
        "wrapping": usage.get("wrapping"),
        "unreadable_files": usage.get("unreadable_files"),
    }


# --- restate's refusals, said in words ---------------------------------------

_OLD_PROXY = "does not take"
_WRONG_KEY = "no secret key for it was given"
_NO_DECRYPT = "--decrypt-with"


def explain(run: models.BackupRun, result: Any) -> bool:
    """A failed rewrap whose cause restate names: say it on the run in the
    reader's language, restate's own words kept after it; True when said."""
    text = str(run.message or "")
    failures = result.get("failures") if isinstance(result, dict) else None
    detail = " ".join(str(f.get("error", "")) for f in failures or []
                      if isinstance(f, dict))  # fmt: skip
    if "restate-proxy" in text and _OLD_PROXY in text:
        said = _(
            "The storage host's restate-proxy is too old to take a rewrap, so "
            "nothing was changed; upgrade restate and restate-proxy there to "
            "%(version)s or later, then start the move again"
        ) % {"version": RESTATE_REWRAP_VERSION}
    elif _WRONG_KEY in text or _WRONG_KEY in detail:
        said = _(
            "Some files are sealed to a key that was not handed over for this "
            "move, so nothing was changed for them"
        )
    elif "--rewrap" in text and _NO_DECRYPT in text:
        said = _(
            "restate was not given the secret key the files are sealed to now, "
            "so nothing was changed"
        )
    else:
        return False
    combined = f"{said}: {text}" if text else said
    run.message = combined[:_MESSAGE_LIMIT]  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    return True
