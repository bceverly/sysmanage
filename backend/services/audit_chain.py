# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The audit log's hash chain (ROADMAP 28.5).

Before 28.5 each audit row carried ``integrity_hash``: an unkeyed SHA-256 of
eight of its own columns.  Anyone who could change a row could recompute it,
a deleted row left no trace, and nothing said what order the rows were in.

Now every row is SEALED into a chain, oldest first, by the server's leader
worker a few seconds after it is written (``audit_chain_tick_service``):

* ``chain_seq``   its place in the chain: 1, 2, 3, ... with no gaps;
* ``chain_prev``  the ``chain_hash`` of the row before it;
* ``chain_hash``  HMAC-SHA256(key, seq | prev | digest of EVERY column);
* ``chain_key``   which key sealed it (a fingerprint, never the key).

The key is derived from the server's JWT secret, which lives in OpenBAO (or
the root-only configuration), not in the database: someone who can write the
database but not read that secret cannot forge a seal.  ``verify_chain`` then
finds an edited row (its seal no longer matches), a deleted row (a gap in
``chain_seq``, or a ``chain_prev`` that is not the previous row's hash) and
moved rows (the seal covers ``chain_seq``).

Retention (the Pro+ audit engine's policies) writes a signed marker of
what it deletes first (backend/services/audit_chain_markers.py): a gap a
valid marker names, whose next row links to the recorded seal, is reported
as pruned, not as a gap, and the chain is accepted from the newest marked
prefix on.  Rows sealed under a JWT secret that has since been rotated are
checked against the retired key kept in the keyring
(backend/services/audit_chain_keys.py); retired keys never seal.

What it cannot see, said plainly:

* rows deleted from the END of the chain (the newest).  Each sealing pass
  logs the chain's head (``Audit chain head``) to the server log, which is
  kept outside the database; compare it with ``verify_chain``'s head;
* rows changed before they are sealed (seconds);
* the oldest rows deleted while no marker exists in that database (retention
  before markers): reported as ``unmarked_prefix``, not as tampering;
* rows sealed under a key that is in no keyring (sealed before the keyring
  existed, or the keyring was lost): counted as an unknown key.

Each database is its own chain: the bootstrap database and, with
multi-tenancy on, every tenant database (``iter_host_databases``).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any, Dict, List, Optional

from backend.persistence.models import AuditLog
from backend.services import audit_chain_keys, audit_chain_markers

logger = logging.getLogger(__name__)

GENESIS = "0" * 64
SEAL_BATCH = 2000
DEFAULT_INTERVAL_SECONDS = 15
ERROR_BACKOFF_SECONDS = 60
# The most findings of each kind a verification lists (the counts are whole).
MAX_LISTED = 100

_CONTENT_COLUMNS = (
    "id",
    "timestamp",
    "user_id",
    "username",
    "action_type",
    "entity_type",
    "entity_id",
    "entity_name",
    "description",
    "details",
    "ip_address",
    "user_agent",
    "result",
    "error_message",
    "category",
    "entry_type",
    "integrity_hash",
)


def _secret() -> str:
    from backend.auth import auth_handler  # noqa: PLC0415

    return str(auth_handler.JWT_SECRET or "")


def chain_key(secret: Optional[str] = None) -> bytes:
    """The sealing key: derived from the JWT secret, never stored."""
    material = (secret if secret is not None else _secret()).encode("utf-8")
    return hmac.new(material, b"sysmanage audit chain v1", hashlib.sha256).digest()


def key_id(key: bytes) -> str:
    """A fingerprint naming a key (16 hex), safe to store beside the rows."""
    return hashlib.sha256(b"key-id|" + key).hexdigest()[:16]


def _text(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str, list, dict)):
        return value
    return str(value)


def row_digest(row) -> str:
    """SHA-256 over every content column of ``row``, canonically encoded."""
    content = {name: _text(getattr(row, name, None)) for name in _CONTENT_COLUMNS}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def seal_value(key: bytes, seq: int, prev: str, digest: str) -> str:
    """The HMAC that seals one row into the chain."""
    message = f"{int(seq)}|{prev}|{digest}".encode("ascii")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _head(session):
    return (
        session.query(AuditLog)
        .filter(AuditLog.chain_seq.isnot(None))
        .order_by(AuditLog.chain_seq.desc())
        .first()
    )


def seal_pending(session, limit: int = SEAL_BATCH) -> int:
    """Seal up to ``limit`` unsealed rows of this database, oldest first,
    and commit.  Returns how many were sealed.  Run by one worker at a time
    (the leader); the unique ``chain_seq`` refuses a second sealer's rows."""
    pending = (
        session.query(AuditLog)
        .filter(AuditLog.chain_seq.is_(None))
        .order_by(AuditLog.timestamp.asc(), AuditLog.id.asc())
        .limit(limit)
        .all()
    )
    if not pending:
        return 0
    key = chain_key()
    kid = key_id(key)
    head = _head(session)
    seq = head.chain_seq if head is not None else 0
    prev = head.chain_hash if head is not None else GENESIS
    for row in pending:
        seq += 1
        row.chain_seq = seq
        row.chain_prev = prev
        row.chain_key = kid
        row.chain_hash = seal_value(key, seq, prev, row_digest(row))
        prev = row.chain_hash
    session.commit()
    return len(pending)


def _new_report() -> Dict[str, Any]:
    return {
        "sealed": 0,
        "verified": 0,
        "unsealed": 0,
        "first_seq": None,
        "head_seq": None,
        "head_hash": None,
        "edited": [],
        "edited_count": 0,
        "gaps": [],
        "gap_count": 0,
        "broken_links": [],
        "broken_link_count": 0,
        "unknown_key_count": 0,
        "verified_retired": 0,
        "pruned": 0,
        "pruned_prefix_through": None,
        "unmarked_prefix": None,
        "markers": 0,
        "forged_markers": 0,
        "unknown_key_markers": 0,
        "valid": True,
    }


_COUNTS = {
    "edited": "edited_count",
    "gaps": "gap_count",
    "broken_links": "broken_link_count",
}


def _note(report: Dict[str, Any], kind: str, item: Any) -> None:
    report[_COUNTS[kind]] += 1
    if len(report[kind]) < MAX_LISTED:
        report[kind].append(item)


def _check_first(report, row, index) -> None:
    """The oldest remaining row: accepted after a marked prefix whose last
    seal it links to; an unmarked missing prefix is a gap once this
    database has markers, and only reported when it has none (retention
    from before markers existed)."""
    if row.chain_seq <= 1:
        return
    marked = index.prefix_before(row.chain_seq)
    if marked is not None and marked[1] == row.chain_prev:
        report["pruned_prefix_through"] = row.chain_seq - 1
        report["pruned"] += row.chain_seq - marked[0]
        return
    if index.valid == 0:
        report["unmarked_prefix"] = [1, row.chain_seq - 1]
        return
    _note(report, "gaps", [index.newest_through(row.chain_seq) + 1, row.chain_seq - 1])


def _check_link(report, row, previous, index) -> None:
    if previous is None:
        _check_first(report, row, index)
        return
    if row.chain_seq != previous.chain_seq + 1:
        first, last = previous.chain_seq + 1, row.chain_seq - 1
        pruned_seal = index.covers(first, last)
        if pruned_seal is not None and pruned_seal == row.chain_prev:
            report["pruned"] += last - first + 1
            return
        _note(report, "gaps", [first, last])
    if row.chain_prev != previous.chain_hash:
        _note(report, "broken_links", row.chain_seq)


def _check_row(report, row, previous, keys: Dict[str, bytes], kid: str, index):
    _check_link(report, row, previous, index)
    key = keys.get(row.chain_key)
    if key is None:
        report["unknown_key_count"] += 1
        return
    expected = seal_value(key, row.chain_seq, row.chain_prev or "", row_digest(row))
    if hmac.compare_digest(expected, row.chain_hash or ""):
        report["verified"] += 1
        if row.chain_key != kid:
            report["verified_retired"] += 1
    else:
        _note(report, "edited", {"seq": row.chain_seq, "id": str(row.id)})


def known_keys(
    secret: Optional[str] = None, keyring: Optional[Dict[str, bytes]] = None
) -> Dict[str, bytes]:
    """Key id -> key for verification: the retired keys of the keyring and
    the current key (which wins on a clash)."""
    keys = dict(audit_chain_keys.load_keyring() if keyring is None else keyring)
    key = chain_key(secret)
    keys[key_id(key)] = key
    return keys


def verify_chain(
    session,
    secret: Optional[str] = None,
    keyring: Optional[Dict[str, bytes]] = None,
) -> Dict[str, Any]:
    """Walk this database's chain from its oldest remaining row and report
    what does not hold.  ``valid`` is False on any edit, gap, broken link
    or forged prune marker; rows sealed by a key in no keyring are counted,
    not judged.  ``keyring`` (key id -> key) replaces the keyring file."""
    keys = known_keys(secret, keyring)
    kid = key_id(chain_key(secret))
    index = audit_chain_markers.load_index(session, keys)
    report = _new_report()
    report["markers"] = index.valid
    report["forged_markers"] = index.forged
    report["unknown_key_markers"] = index.unknown_key
    report["unsealed"] = (
        session.query(AuditLog).filter(AuditLog.chain_seq.is_(None)).count()
    )
    previous = None
    query = (
        session.query(AuditLog)
        .filter(AuditLog.chain_seq.isnot(None))
        .order_by(AuditLog.chain_seq.asc())
        .yield_per(1000)
    )
    for row in query:
        if previous is None:
            report["first_seq"] = row.chain_seq
        report["sealed"] += 1
        _check_row(report, row, previous, keys, kid, index)
        previous = row
    if previous is not None:
        report["head_seq"] = previous.chain_seq
        report["head_hash"] = previous.chain_hash
    report["valid"] = not (
        report["edited_count"]
        or report["gap_count"]
        or report["broken_link_count"]
        or report["forged_markers"]
    )
    return report


def run_one_pass() -> Dict[str, int]:
    """Seal every database's pending rows; log each chain head that moved."""
    from backend.persistence.partitions import (  # noqa: PLC0415
        iter_host_databases,
    )

    sealed: Dict[str, int] = {}
    # Remember the key in use, so its seals still verify after the JWT
    # secret is rotated (verification only; it never seals again).
    current = chain_key()
    audit_chain_keys.remember(key_id(current), current)
    for label, _, session in iter_host_databases():
        try:
            count = 0
            while True:
                batch = seal_pending(session)
                count += batch
                if batch < SEAL_BATCH:
                    break
            if count:
                head = _head(session)
                # Kept outside the database: what a truncated chain is
                # compared with.
                logger.info(
                    "Audit chain head (%s): seq %s hash %s (%d sealed)",
                    label,
                    head.chain_seq,
                    head.chain_hash,
                    count,
                )
            sealed[label] = count
        except Exception as error:  # pylint: disable=broad-exception-caught
            session.rollback()
            logger.error("Could not seal the audit chain of %s: %s", label, error)
        finally:
            session.close()
    return sealed


async def audit_chain_tick_service(
    interval_seconds: int = DEFAULT_INTERVAL_SECONDS,
) -> None:
    """Background service: seal new audit rows every few seconds (leader
    only: start it with ``singleton_task``)."""
    from backend.startup.tick_runner import run_periodic  # noqa: PLC0415

    await run_periodic(
        "Audit chain sealer",
        run_one_pass,
        interval_seconds,
        ERROR_BACKOFF_SECONDS,
        logger=logger,
    )


def verify_all() -> List[Dict[str, Any]]:
    """``verify_chain`` for every database this server holds audit rows in."""
    from backend.persistence.partitions import (  # noqa: PLC0415
        iter_host_databases,
    )

    reports = []
    for label, tenant_id, session in iter_host_databases():
        try:
            report = verify_chain(session)
        finally:
            session.close()
        report["database"] = label
        report["tenant_id"] = tenant_id
        reports.append(report)
    return reports
