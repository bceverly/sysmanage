# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Snapshot signing (Pro+ backup_engine, ROADMAP 24.6).

A snapshot is signed by the STORAGE host, never by the host it backs up --
a host that could sign could vouch for a snapshot it altered.  When the
target has a signer (``backup_target.sign_fingerprint``, set by
backup_engine) and the storage host's restate signs (``sign`` in the
policy's storage abilities), a good capture is followed by a ``sign`` run
on the storage host BEFORE ``protect``: restate cannot sign a snapshot that
protect already made immutable.  The run carries ``needs_key``; the storage
host's agent fetches the signer's secret key for that run only
(``backup_key_release``) and removes it when the run ends.

A sign that fails never holds the chain back: protect, seal and prune run
regardless, and the snapshot stays unsigned (restores then need the
operator's explicit acknowledgment, as in Community).

The backed-up hosts get the signer's PUBLIC key with their job files
(``trusted_key``), so restate checks every restore against it and refuses
a bad signature or another key's (exit 4, run status ``untrusted``).
"""

import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

SIGN = "sign"
_FINGERPRINT_MAX = 64
# restate 5.4: the storage host signs with an OpenPGP and a post-quantum key
# at once, and its restate-proxy serves index.sig.pq (storage ability); a
# host's restate checks both signatures (host ability).  Same word for both.
DUAL = "dual_signatures"
# The agent stores the signer's post-quantum public key: its root helper takes
# <policy>.trusted.pq.pub (agent 3.16.1.52).  Every older agent's helper refused
# the file, so a configure carrying it failed on every host with a dual-signing
# restate and no host backed up (production, 2026-12-27): the key is sent only
# to an agent that reports this.
PQ_FILE = "trusted_pq_file"


def target_of(
    db: Session, policy: models.BackupPolicy
) -> Optional[models.BackupTarget]:
    return (
        db.query(models.BackupTarget)
        .filter(models.BackupTarget.id == policy.target_id)
        .first()
    )


def signing_on(target: Optional[models.BackupTarget]) -> bool:
    """The target has a signer: its public key and the secret key's
    reference (the secret itself is in OpenBAO, read by backup_engine)."""
    return bool(
        target is not None
        and getattr(target, "sign_public_key", None)
        and getattr(target, "sign_key_ref", None)
    )


def pq_signing_on(target: Optional[models.BackupTarget]) -> bool:
    """The target's signer has its post-quantum half too (28.18)."""
    return bool(
        signing_on(target)
        and getattr(target, "sign_pq_public_key", None)
        and getattr(target, "sign_pq_key_ref", None)
    )


def _listed(text: Any, word: str) -> bool:
    try:
        found = json.loads(text or "[]")
    except ValueError:
        return False
    return isinstance(found, list) and word in found


def storage_signs(policy: models.BackupPolicy) -> bool:
    """The policy's storage host reported a restate that signs."""
    return _listed(policy.storage_abilities, SIGN)


def storage_dual(policy: models.BackupPolicy) -> bool:
    """The storage host's restate AND restate-proxy are 5.4 or later: a
    dual-signed snapshot is written there and served from there.  The hard
    ordering of 28.18 -- an older proxy refuses index.sig.pq (a capture
    through it then fails), an older ingest or prune mishandles it -- so no
    snapshot is dual-signed before this."""
    return _listed(policy.storage_abilities, DUAL)


def dual_wanted(db: Session, policy: models.BackupPolicy) -> bool:
    """Sign this policy's new snapshots with both keys."""
    return (
        wanted(db, policy)
        and pq_signing_on(target_of(db, policy))
        and storage_dual(policy)
    )


def host_trusted_keys(
    policy: models.BackupPolicy, target: Optional[models.BackupTarget]
) -> Dict[str, Any]:
    """The signer's public keys for a backed-up host's configure: the OpenPGP
    one always (sent whether or not backup_engine is loaded -- a lapsed
    license must not turn signature checking off), the post-quantum one only
    to a host whose restate checks index.sig.pq (``dual_signatures``): a
    restate before 5.2 cannot read such a key, and a host that checks only
    OpenPGP still verifies a dual-signed snapshot by its index.sig."""
    out: Dict[str, Any] = {}
    if getattr(target, "sign_public_key", None):
        out["trusted_key"] = target.sign_public_key
        if (
            pq_signing_on(target)
            and _listed(policy.host_abilities, DUAL)
            and _listed(policy.host_abilities, PQ_FILE)
        ):
            out["trusted_pq_key"] = target.sign_pq_public_key
    return out


def storage_trusted_keys(
    policy: models.BackupPolicy, target: Optional[models.BackupTarget]
) -> Dict[str, Any]:
    """The same for the storage host's ``signatures`` listing."""
    out: Dict[str, Any] = {}
    if getattr(target, "sign_public_key", None):
        out["trusted_key"] = target.sign_public_key
        if (
            pq_signing_on(target)
            and storage_dual(policy)
            and _listed(policy.storage_abilities, PQ_FILE)
        ):
            out["trusted_pq_key"] = target.sign_pq_public_key
    return out


def add_pq_signer(db: Session, target: Optional[models.BackupTarget]) -> bool:
    """Security on by default (28.18): a target that signs, whose storage
    host can now dual-sign, gets its post-quantum signing key -- no setting,
    no button.  Pro+: needs the engine (it makes and escrows the key).  True
    when one was made; failures are logged, never raised (the tick goes on)."""
    if not signing_on(target) or pq_signing_on(target):
        return False
    engine = module_loader.get_module("backup_engine")
    if engine is None or not hasattr(engine, "enable_pq_signing"):
        return False
    policies = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.target_id == target.id)
        .all()
    )
    if not any(storage_dual(policy) for policy in policies):
        return False
    try:
        engine.enable_pq_signing(db, target, policies)
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Backup target %s: the post-quantum snapshot signing key could not "
            "be made; snapshots stay signed with the OpenPGP key alone",
            target.id,
        )
        return False
    logger.info(
        "Backup target %s: snapshots are now signed with a post-quantum key too (%s)",
        target.id,
        target.sign_pq_fingerprint,
    )
    return True


def wanted(db: Session, policy: models.BackupPolicy) -> bool:
    """Should this policy's new snapshots be signed?  Signing is Pro+: after a
    lapse it stops quietly rather than failing a sign job after every
    capture, and restores keep checking the signatures already made
    (``trusted_key`` is sent in every edition)."""
    return (
        signing_on(target_of(db, policy))
        and storage_signs(policy)
        and module_loader.get_module("backup_engine") is not None
    )


def queue_sign(
    db: Session, policy: models.BackupPolicy, storage_id: Any, snapshot: str
) -> models.BackupRun:
    """Sign ``snapshot`` on the storage host.  Never the key itself (this
    goes through the queue and the run row): the agent fetches it for this
    run (backup_key_release)."""
    return jobs._queue(  # pylint: disable=protected-access
        db,
        policy,
        storage_id,
        SIGN,
        CommandType.BACKUP_RUN,
        {
            "policy_id": str(policy.id),
            "action": SIGN,
            "snapshot": snapshot,
            "needs_key": True,
        },
        jobs.SYSTEM_ACTOR,
    )


def record_signed(
    db: Session, run: models.BackupRun, policy: models.BackupPolicy, result: Dict
) -> Optional[models.BackupSnapshot]:
    """A good sign run: the snapshot it names is signed, by ``signer``.
    restate's result names it as ``REPO::NAME`` (``signed``)."""
    if run.status != "ok":
        logger.error(
            "Backup policy %s: signing snapshot on storage host %s ended %s (%s); "
            "the snapshot stays unsigned and the chain goes on",
            policy.id,
            run.host_id,
            run.status,
            run.message,
        )
        return None
    name = _snapshot_name(result.get("signed")) or _snapshot_name(
        _run_parameters(run).get("snapshot")
    )
    if not name:
        return None
    row = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.name == name,
        )
        .first()
    )
    if row is None:
        return None
    row.signed = True
    signer = signer_of(result)
    if signer:
        row.signer = signer[:_FINGERPRINT_MAX]
    logger.info(
        "Backup snapshot %s of policy %s signed by %s", name, policy.id, row.signer
    )
    return row


def record_listing(
    db: Session, run: models.BackupRun, policy: models.BackupPolicy, result: Dict
) -> None:
    """A storage-side ``signatures`` run (restate ``snapshots`` checked
    against the signer's key): each snapshot it found signed by a trusted
    key is signed.  This puts back what a lost catalog forgot (lab, t14,
    2026-11-03: a deleted policy cascaded the rows; du restored them as
    unsigned).  It only ever adds a signature: a snapshot restate does not
    vouch for keeps what the catalog says, and every restore is checked on
    the host regardless.  Only the storage host runs it -- never take a
    backed-up host's word for its own snapshots.

    restate 5.5.0.1+: a snapshot whose signatures could not be read is listed
    with ``signature_error`` (no signed/trusted fields) and the run exits 2,
    "the list is not whole".  That is an incomplete list, never "unsigned":
    the trusted entries it does carry still count (this only adds
    signatures), and the unreadable ones are logged and left as they were."""
    entries = result.get("snapshots")
    entries = entries if isinstance(entries, list) else []
    unreadable = [
        e for e in entries if isinstance(e, dict) and e.get("signature_error")
    ]
    if unreadable:
        logger.warning(
            "Backup policy %s: storage host %s could not read the signatures of "
            "%d snapshot(s), so the list is incomplete; they keep what the "
            "catalog says: %s",
            policy.id,
            run.host_id,
            len(unreadable),
            "; ".join(
                f"{e.get('name')}: {e.get('signature_error')}" for e in unreadable[:5]
            ),
        )
    if run.status != "ok" and not unreadable:
        logger.error(
            "Backup policy %s: listing signatures on storage host %s ended %s (%s)",
            policy.id,
            run.host_id,
            run.status,
            run.message,
        )
        return
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("trusted") is not True:
            continue
        name, signer = entry.get("name"), signer_of(entry)
        if not isinstance(name, str) or not signer:
            continue
        row = (
            db.query(models.BackupSnapshot)
            .filter(
                models.BackupSnapshot.policy_id == policy.id,
                models.BackupSnapshot.name == name[:255],
                models.BackupSnapshot.gone_at.is_(None),
            )
            .first()
        )
        if row is not None and not row.signed:
            row.signed = True
            row.signer = signer[:_FINGERPRINT_MAX]
            logger.info(
                "Backup snapshot %s of policy %s: signature by %s found on storage",
                row.name,
                policy.id,
                row.signer,
            )


def signer_of(result: Dict[str, Any]) -> Optional[str]:
    """Who signed, as the Signing panel names the target's key: the OpenPGP
    signer of a dual-signed snapshot (restate 5.4 reports the last key it
    signed with, the post-quantum one, as ``signer``), else ``signer``."""
    for each in result.get("signatures") or []:
        if isinstance(each, dict) and each.get("kind") == "openpgp":
            found = each.get("signer")
            if isinstance(found, str) and found:
                return found
    signer = result.get("signer")
    return signer if isinstance(signer, str) and signer else None


def _snapshot_name(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not value:
        return None
    return value.rsplit("::", 1)[-1][:255]


def _run_parameters(run: models.BackupRun) -> Dict[str, Any]:
    try:
        value = json.loads(run.parameters) if run.parameters else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}
