# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Nonces of signed federation requests already accepted (ROADMAP 28.4).

A version-2 federation signature carries a timestamp and a random nonce;
the receiver refuses a nonce it has already accepted while the timestamp
is still inside the clock-skew window.  The nonce used to be remembered in
process memory, so a captured request replayed to another uvicorn worker,
or to the same server after a restart, was accepted again.  This table is
the shared, durable memory: the primary key makes the claim atomic across
workers, and rows are pruned once their window has passed.
"""

from sqlalchemy import BigInteger, Column, String

from backend.persistence.db import Base


class FederationRequestNonce(Base):
    """One accepted federation request nonce, kept until ``expires_at``."""

    __tablename__ = "federation_request_nonce"

    nonce = Column(String(64), primary_key=True)
    # Epoch seconds after which the nonce may be forgotten: its timestamp
    # is then outside the window, so the request is refused anyway.
    expires_at = Column(BigInteger, nullable=False, index=True)

    def __repr__(self):
        return f"<FederationRequestNonce(expires_at={self.expires_at})>"
