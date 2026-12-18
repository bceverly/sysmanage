# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Signed "pruned up to here" markers for the audit chain (ROADMAP 28.5).

Audit retention deletes rows, which the chain reports as gaps -- correctly,
since a deleted row is what a gap means.  So retention now says what it
deleted before it deletes it: ``record_prune`` writes one
``AuditChainMarker`` holding each run of sequence numbers it removes and the
seal (``chain_hash``) of the last row of each run, signed (HMAC-SHA256) with
the current chain key.  ``verify_chain`` then accepts a gap only when signed
markers name exactly that run AND the row after it links to the recorded
seal, and accepts the chain from the newest marked prefix on.  Someone who
can write the database but not read the server's secret can delete rows but
cannot write a marker that verifies.

Marker signatures are checked with the current key or a retired one from the
keyring (backend/services/audit_chain_keys.py); a marker that fails its check
makes the chain invalid (it was written or edited by someone without the key).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from backend.persistence.models import AuditChainMarker

MARKER_VERSION = 1


def _payload(marker) -> bytes:
    created = marker.created_at
    body = {
        "v": MARKER_VERSION,
        "created_at": created.isoformat() if created else None,
        "reason": marker.reason or "",
        "through_seq": int(marker.through_seq),
        "through_hash": marker.through_hash,
        "pruned_count": int(marker.pruned_count),
        "ranges": [[int(a), int(b), str(h)] for a, b, h in marker.ranges or []],
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def marker_signature(key: bytes, marker) -> str:
    """The HMAC that signs ``marker`` (domain-separated from row seals)."""
    return hmac.new(key, b"marker|" + _payload(marker), hashlib.sha256).hexdigest()


def runs(rows: Iterable[Any]) -> List[List[Any]]:
    """Consecutive sequence numbers of sealed ``rows`` as
    ``[[first, last, chain_hash of last], ...]``, ascending.  Unsealed rows
    are not in the chain and are left out."""
    sealed = sorted(
        (row for row in rows if getattr(row, "chain_seq", None) is not None),
        key=lambda row: row.chain_seq,
    )
    found: List[List[Any]] = []
    for row in sealed:
        if found and row.chain_seq == found[-1][1] + 1:
            found[-1][1] = row.chain_seq
            found[-1][2] = row.chain_hash
        else:
            found.append([row.chain_seq, row.chain_seq, row.chain_hash])
    return found


def record_prune(session, rows: Iterable[Any], reason: str = "") -> Optional[Any]:
    """Add (not commit) a signed marker for the sealed ``rows`` about to be
    deleted; the caller deletes them and commits in the same transaction.
    None when no row is sealed."""
    from backend.services.audit_chain import chain_key, key_id  # noqa: PLC0415

    found = runs(rows)
    if not found:
        return None
    key = chain_key()
    marker = AuditChainMarker(
        created_at=datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0),
        reason=(reason or "")[:200],
        through_seq=found[-1][1],
        through_hash=found[-1][2],
        pruned_count=sum(last - first + 1 for first, last, _hash in found),
        ranges=found,
        chain_key=key_id(key),
    )
    marker.signature = marker_signature(key, marker)
    session.add(marker)
    return marker


class PruneIndex:
    """The runs that valid markers vouch for, for ``verify_chain``."""

    def __init__(self) -> None:
        self.by_first: Dict[int, Tuple[int, str]] = {}
        self.by_last: Dict[int, Tuple[int, str]] = {}
        self.valid = 0
        self.forged = 0
        self.unknown_key = 0

    def add(self, marker) -> None:
        for first, last, last_hash in marker.ranges or []:
            self.by_first[int(first)] = (int(last), str(last_hash))
            self.by_last[int(last)] = (int(first), str(last_hash))

    def covers(self, first: int, last: int) -> Optional[str]:
        """The seal of row ``last`` when marked runs cover exactly
        ``first``..``last``; else None."""
        current = first
        while True:
            run = self.by_first.get(current)
            if run is None or run[0] > last:
                return None
            if run[0] == last:
                return run[1]
            current = run[0] + 1

    def prefix_before(self, seq: int) -> Optional[Tuple[int, str]]:
        """``(first, seal)`` of the marked run ending just before ``seq``."""
        run = self.by_last.get(seq - 1)
        if run is None:
            return None
        return run[0], run[1]

    def newest_through(self, below: int) -> int:
        """The highest marked sequence number below ``below`` (0 if none)."""
        return max((last for last in self.by_last if last < below), default=0)


def load_index(session, keys: Dict[str, bytes]) -> PruneIndex:
    """Check every marker of this database with ``keys`` (key id -> key)."""
    index = PruneIndex()
    for marker in session.query(AuditChainMarker).order_by(AuditChainMarker.id):
        key = keys.get(marker.chain_key)
        if key is None:
            index.unknown_key += 1
            continue
        if not hmac.compare_digest(
            marker_signature(key, marker), marker.signature or ""
        ):
            index.forged += 1
            continue
        index.valid += 1
        index.add(marker)
    return index
