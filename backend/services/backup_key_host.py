# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A tenant's key host (ROADMAP 28.5, MULTITENANT_SAAS; decided by Bryan
2026-12-27).

A repository encrypted to the tenant's own key (backup_tenant_key) can be
read only with the tenant's secret key, which SysManage never holds.  The
tenant designates ONE of its own hosts as its key host and installs the
secret key there itself, as root, in ``/etc/restate/tenant-key`` (the
documented step; never an upload through SysManage, so the key never
crosses the server, its message queue, its database or its logs -- an
upload would pass through the server's TLS endpoint in the clear, which is
exactly what operator-blind keys rule out).  Then restoring, browsing, a
full-read verification and a restore drill of such a repository run their
decrypting step on that host's agent:

1. the storage host writes a restate-proxy grant for the key host: read
   only, that one snapshot (or the repository, for a verification), one
   session, a few hours -- only the token's SHA-256 reaches it
   (backup_key_host_runs);
2. the key host's agent reads through it with the secret key installed
   there and restate's ``decrypt_with`` -- the agent never reads the key;
   the job names the files and restate, as root, opens them.

The server never sees the key, and the storage host (the operator's) sees
only what it always holds: ciphertext.  A restore lands on the key host
(its staging directory; in place only for the key host's own backups).
What its agent last reported -- the key there and safely owned, the PUBLIC
key's fingerprint, what its restate can do -- is kept here (``kh_check``),
never the key.

Without a key host, or with one that is offline or does not hold the
tenant's current key, these operations refuse with the reason and the
by-hand runbook stays the way back.  Nothing here needs a license: it reads
the tenant's own backups (never hold safety hostage).
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import backup_tenant_key as tenant_key
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

CHECK = "kh_check"  # run action (stored and sent)
AGENT_CHECK = "key_host_check"
STORAGE_ABILITY = "key_host_grant"  # the storage agent writes such grants
OPS = ("list", "restore", "verify", "drill")
INSTALLED, MISSING, UNSAFE = "installed", "missing", "unsafe"
MAX_CANDIDATES = 500


class KeyHostRefused(Exception):
    """The operation cannot run through the key host now; ``code`` says why
    and ``detail`` is the translated text."""

    def __init__(self, code: str, detail: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when is not None else None


def current(db: Session) -> Optional[models.BackupKeyHost]:
    return (
        db.query(models.BackupKeyHost)
        .order_by(models.BackupKeyHost.set_at.desc())
        .first()
    )


def online(host: Optional[models.Host]) -> bool:
    return bool(host is not None and host.active and host.status == "up")


def abilities(row: Optional[models.BackupKeyHost]) -> List[str]:
    try:
        found = json.loads(row.abilities or "[]") if row is not None else []
    except (TypeError, ValueError):
        return []
    return [str(item) for item in found] if isinstance(found, list) else []


def _norm(key_id: Optional[str]) -> str:
    return "".join((key_id or "").split()).upper()


def matches(db: Session, row: Optional[models.BackupKeyHost]) -> bool:
    """The key host holds the tenant's CURRENT key (its public half, as the
    agent read it, has the same fingerprint)."""
    key = tenant_key.current(db)
    if row is None or key is None or not row.key_id:
        return False
    return _norm(key.fingerprint) in {_norm(k) for k in row.key_id.split(",")}


def _host(db: Session, row: Optional[models.BackupKeyHost]) -> Optional[models.Host]:
    return db.get(models.Host, row.host_id) if row is not None else None


def reason(db: Session, op: Optional[str] = None) -> Optional[str]:
    """Why an operation cannot run through the key host (a code), or None."""
    row = current(db)
    if row is None:
        return "no_key_host"
    if not online(_host(db, row)):
        return "offline"
    if row.key_state is None:
        return "not_checked"
    if row.key_state != INSTALLED:
        return row.key_state if row.key_state in (MISSING, UNSAFE) else "missing"
    if not matches(db, row):
        return "mismatch"
    if op is not None and op not in abilities(row):
        return "restate"
    return None


def refusal_text(code: str, fqdn: str = "") -> str:
    """Why, translated, with the way back by hand."""
    texts = {
        "no_key_host": lambda: _(
            "This backup is encrypted to your organization's own backup key, "
            "which SysManage never holds. Choose a key host (Backups, Storage) "
            "to read it in the app, or restore it by hand with restate and "
            "that key, as the tenant restore runbook describes."
        ),
        "offline": lambda: _(
            "Your key host %(host)s is offline. Bring it back, choose another "
            "key host, or restore by hand with restate and your key."
        )
        % {"host": fqdn},
        "not_checked": lambda: _(
            "Your key host %(host)s has not reported its key yet; check it "
            "again from Backups, Storage."
        )
        % {"host": fqdn},
        MISSING: lambda: _(
            "Your key host %(host)s does not hold a usable secret key in "
            "/etc/restate/tenant-key; install it there as root, as the tenant "
            "restore runbook describes."
        )
        % {"host": fqdn},
        UNSAFE: lambda: _(
            "The secret key on your key host %(host)s is not safely kept: it "
            "must be owned by root and readable by no one else."
        )
        % {"host": fqdn},
        "mismatch": lambda: _(
            "Your key host %(host)s holds a different key than your current "
            "backup key; install the current one there."
        )
        % {"host": fqdn},
        "restate": lambda: _(
            "The restate or agent on your key host %(host)s cannot do this "
            "yet; upgrade them."
        )
        % {"host": fqdn},
        "storage_restate": lambda: _(
            "This backup's storage host cannot grant your key host a read "
            "yet; upgrade its agent and restate."
        ),
    }
    return texts.get(code, texts["no_key_host"])()


def refuse(db: Session, code: str) -> KeyHostRefused:
    row = current(db)
    host = _host(db, row)
    return KeyHostRefused(code, refusal_text(code, getattr(host, "fqdn", "") or ""))


def in_place_text(fqdn: str) -> str:
    return _(
        "A restore decrypted on your key host %(host)s lands in its staging "
        "directory; only the key host's own backups can be restored into place."
    ) % {"host": fqdn}


def packages_text() -> str:
    return _("A package restore cannot run through the key host")


def no_snapshot_text() -> str:
    return _("This host has no snapshot to test yet")


def busy_text() -> str:
    return _("A restore drill on the key host is already running")


def routes(policy: Optional[models.BackupPolicy], where: Optional[str]) -> bool:
    """A read of this repository decrypts on the key host: the CURRENT
    repository of a policy encrypted to the tenant's own key."""
    return bool(
        policy is not None
        and getattr(policy, "tenant_keyed", False)
        and jobs.escrow_keyed(policy)
        and where == jobs.CURRENT
    )


def key_host_for(db: Session, policy: models.BackupPolicy, op: str) -> models.Host:
    """The key host that will run ``op`` for ``policy``; KeyHostRefused
    (with the reason) when it cannot now."""
    why = reason(db, op)
    if why is None and STORAGE_ABILITY not in jobs.storage_abilities(policy):
        why = "storage_restate"
    if why is None and not proxy.uses_proxy(jobs.target_of(db, policy)):
        why = "storage_restate"
    if why is not None:
        raise refuse(db, why)
    host = _host(db, current(db))
    assert host is not None  # reason() checked it
    return host


# --- choosing and checking the key host -----------------------------------


def candidates(db: Session) -> List[Dict[str, Any]]:
    """The tenant's hosts that can be its key host (approved, active)."""
    rows = (
        db.query(models.Host)
        .filter(models.Host.active.is_(True))
        .order_by(models.Host.fqdn)
        .limit(MAX_CANDIDATES)
        .all()
    )
    return [{"id": str(h.id), "fqdn": h.fqdn, "online": online(h)}
            for h in rows
            if getattr(h, "approval_status", "approved") == "approved"]  # fmt: skip


def carrier_policy(db: Session, host: models.Host) -> Optional[models.BackupPolicy]:
    """The policy a check run is filed under: the key host's own, else any
    repository on the tenant's key (a run belongs to a policy)."""
    own = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    if own is not None:
        return own
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.tenant_keyed.is_(True))
        .first()
    )


def set_host(db: Session, host: models.Host, who: str) -> models.BackupKeyHost:
    """Make ``host`` the tenant's key host and ask it what it holds.  The
    caller audits and commits."""
    if not tenant_key.applies():
        raise KeyHostRefused(
            "not_available", tenant_key.not_available_text(),
            402 if tenant_key.multitenant() else 404,
        )  # fmt: skip
    for old in db.query(models.BackupKeyHost).all():
        db.delete(old)
    row = models.BackupKeyHost(
        host_id=host.id, set_at=_now(), set_by=(who or "")[:255] or None
    )
    db.add(row)
    db.flush()
    queue_check(db, row, who)
    return row


def clear(db: Session) -> bool:
    found = db.query(models.BackupKeyHost).all()
    for row in found:
        db.delete(row)
    return bool(found)


def queue_check(
    db: Session, row: models.BackupKeyHost, actor: str
) -> Optional[models.BackupRun]:
    """Ask the key host's agent what is installed (no key is sent or
    returned: only whether it is there, how it is kept, the public key's
    fingerprint and what restate can do).  None when no policy can carry the
    run yet (logged; the card says not checked)."""
    host = _host(db, row)
    if host is None:
        return None
    policy = carrier_policy(db, host)
    if policy is None:
        logger.info("Key host %s: no backup policy to file its check under yet",
                    host.id)  # fmt: skip
        return None
    return jobs._queue(  # pylint: disable=protected-access
        db, policy, host.id, CHECK, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": AGENT_CHECK}, actor or jobs.SYSTEM_ACTOR,
    )  # fmt: skip


def _strings(value: Any, limit: int = 16) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(v)[:64] for v in value if isinstance(v, str)][:limit]


def after_check(db: Session, run: models.BackupRun, _policy, result) -> None:
    """Keep what the key host reported (only for the current key host)."""
    row = current(db)
    if row is None or str(row.host_id) != str(run.host_id):
        return
    row.checked_at = _now()
    if run.status != "ok" or not isinstance(result, dict):
        row.key_state = MISSING
        row.message = (run.message or "")[:1000] or None
        return
    state = result.get("state")
    row.key_state = state if state in (INSTALLED, MISSING, UNSAFE) else MISSING
    row.key_id = ",".join(_strings(result.get("key_ids"))) or None
    kinds = _strings(result.get("kinds"))
    row.key_kind = ",".join(kinds) or None
    row.abilities = json.dumps(_strings(result.get("abilities")))
    row.message = "; ".join(_strings(result.get("problems"), 8))[:1000] or None
    logger.info("Key host %s reports its key %s (%s)", run.host_id, row.key_state,
                row.key_id)  # fmt: skip


# --- what the page shows ---------------------------------------------------


def view(db: Session) -> Dict[str, Any]:
    """The key host part of the tenant key card."""
    row = current(db)
    host = _host(db, row)
    out: Dict[str, Any] = {"candidates": candidates(db), "host": None}
    if row is None:
        out["reason"] = "no_key_host"
        return out
    why = reason(db)
    out.update({
        "host": {"id": str(row.host_id), "fqdn": getattr(host, "fqdn", None),
                 "online": online(host)},
        "set_at": _iso(row.set_at), "set_by": row.set_by,
        "checked_at": _iso(row.checked_at), "key_state": row.key_state,
        "key_ids": row.key_id.split(",") if row.key_id else [],
        "key_kind": row.key_kind, "abilities": abilities(row),
        "message": row.message, "matches": matches(db, row),
        "ready": why is None, "reason": why,
    })  # fmt: skip
    return out


def describe(db: Session) -> Tuple[Optional[str], Optional[str]]:
    """``(host id, fqdn)`` of the key host, for audit details."""
    row = current(db)
    host = _host(db, row)
    return (str(row.host_id) if row else None, getattr(host, "fqdn", None))
