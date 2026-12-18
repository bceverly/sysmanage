# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What audit retention removed from the hash chain (ROADMAP 28.5).

A retention policy deletes audit rows, which the chain would otherwise
report as gaps.  Before deleting sealed rows, the pruner writes one marker:
the sequence ranges it removes, with the seal (``chain_hash``) of the last
row of each range, signed with the chain key.  Verification accepts a gap
only when a marker with a valid signature names exactly that range and the
row after it links to the recorded hash (backend/services/audit_chain.py).
"""

from sqlalchemy import JSON, BigInteger, Column, DateTime, Integer, String

from backend.persistence.db import Base


class AuditChainMarker(Base):
    """One signed "pruned up to here" record."""

    __tablename__ = "audit_chain_marker"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(DateTime, nullable=False)
    reason = Column(String(200), nullable=True)
    # The highest sequence number this prune removed, and its seal.
    through_seq = Column(BigInteger, nullable=False)
    through_hash = Column(String(64), nullable=False)
    pruned_count = Column(Integer, nullable=False)
    # [[first_seq, last_seq, chain_hash of last_seq], ...], ascending.
    ranges = Column(JSON, nullable=False)
    chain_key = Column(String(16), nullable=False)
    signature = Column(String(64), nullable=False)
