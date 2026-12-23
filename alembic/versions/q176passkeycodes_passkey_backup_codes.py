# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup codes for users whose second factor is a passkey.

A user's first passkey comes with a set of single-use backup codes (the
recovery path, and under the phishing-resistant requirement the only
fallback).  A user with an authenticator app keeps its codes on
``user_mfa_enrollment``; a user without one has nowhere to keep them, so
``user_passkey_preference`` gains ``backup_codes_hashed`` (a JSON list of
Argon2 hashes, NULL when none were issued).

Additive only; idempotent (the add and the drop are guarded) and identical
on SQLite and PostgreSQL.

Revision ID: q176passkeycodes
Revises: q175passkeys
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q176passkeycodes"
down_revision: Union[str, None] = "q175passkeys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_passkey_preference"
COLUMN = "backup_codes_hashed"


def _columns() -> set:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return set()
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    if COLUMN in _columns():
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    if COLUMN not in _columns():
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column(COLUMN)
