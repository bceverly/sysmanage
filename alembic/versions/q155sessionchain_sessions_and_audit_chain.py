# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Session revocation, the audit hash chain, and link tokens hashed at rest
(ROADMAP 28.5).

* ``user.sessions_valid_after``: tokens issued before it are refused
  (backend/auth/session_state.py).
* ``revoked_session``: signed-out sign-ins, kept until their refresh token
  would have expired.
* ``audit_log.chain_seq`` / ``chain_prev`` / ``chain_hash`` / ``chain_key``:
  the hash chain (backend/services/audit_chain.py).  Existing rows are sealed
  by the server's sealer after the upgrade, oldest first.
* ``password_reset_token.token`` and ``user_invitation.token`` held the
  emailed link's token in clear; each existing value is replaced by its
  SHA-256, which is what the server now looks up, so links already mailed
  keep working.  A value that is already a digest is left alone.

Idempotent and identical on SQLite and PostgreSQL.  The downgrade drops the
new columns and table; hashed link tokens stay hashed (their plaintext is
gone), so links outstanding at a downgrade stop working.

Revision ID: q155sessionchain
Revises: q154sharedroles
"""

import hashlib
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q155sessionchain"
down_revision: Union[str, None] = "q154sharedroles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_HEX = frozenset("0123456789abcdef")

CHAIN_COLUMNS = (
    ("chain_seq", sa.BigInteger()),
    ("chain_prev", sa.String(length=64)),
    ("chain_hash", sa.String(length=64)),
    ("chain_key", sa.String(length=16)),
)
CHAIN_INDEX = "ix_audit_log_chain_seq"


def _inspector():
    return sa.inspect(op.get_bind())


def _columns(table):
    inspector = _inspector()
    if table not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(table)}


def _is_digest(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value.lower()) <= _HEX


def _hash_tokens(table: str) -> None:
    """Replace every clear token in ``table`` by its SHA-256."""
    if _columns(table) is None:
        return
    bind = op.get_bind()
    meta = sa.MetaData()
    # Matched by the token itself (unique), never by id: the id column is a
    # UUID on PostgreSQL and a string here would not compare with it.
    tokens = sa.Table(table, meta, sa.Column("token", sa.String()))
    rows = bind.execute(sa.select(tokens.c.token)).fetchall()
    for (token,) in rows:
        if token is None or _is_digest(token):
            continue
        digest = hashlib.sha256(str(token).encode("utf-8")).hexdigest()
        bind.execute(
            tokens.update().where(tokens.c.token == token).values(token=digest)
        )


def upgrade() -> None:
    have = _columns("user")
    if have is not None and "sessions_valid_after" not in have:
        op.add_column(
            "user", sa.Column("sessions_valid_after", sa.DateTime(), nullable=True)
        )

    if "revoked_session" not in _inspector().get_table_names():
        op.create_table(
            "revoked_session",
            sa.Column("sid", sa.String(length=64), primary_key=True),
            sa.Column("revoked_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
        )
        op.create_index(
            "ix_revoked_session_expires_at", "revoked_session", ["expires_at"]
        )

    have = _columns("audit_log")
    if have is not None:
        for name, column_type in CHAIN_COLUMNS:
            if name not in have:
                op.add_column("audit_log", sa.Column(name, column_type, nullable=True))
        indexes = {ix["name"] for ix in _inspector().get_indexes("audit_log")}
        if CHAIN_INDEX not in indexes:
            op.create_index(CHAIN_INDEX, "audit_log", ["chain_seq"], unique=True)

    _hash_tokens("password_reset_token")
    _hash_tokens("user_invitation")


def downgrade() -> None:
    have = _columns("audit_log")
    if have is not None:
        indexes = {ix["name"] for ix in _inspector().get_indexes("audit_log")}
        if CHAIN_INDEX in indexes:
            op.drop_index(CHAIN_INDEX, table_name="audit_log")
        with op.batch_alter_table("audit_log") as batch:
            for name, _type in CHAIN_COLUMNS:
                if name in have:
                    batch.drop_column(name)

    if "revoked_session" in _inspector().get_table_names():
        op.drop_table("revoked_session")

    have = _columns("user")
    if have is not None and "sessions_valid_after" in have:
        with op.batch_alter_table("user") as batch:
            batch.drop_column("sessions_valid_after")
