# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""MFA TOTP replay protection: remember the last accepted time step.

RFC 6238 section 5.2: a verifier must not accept the second attempt of the
same one-time password.  ``user_mfa_enrollment.last_totp_step`` holds the
time step (unix time // period) of the last TOTP code accepted for the
enrollment; a code is refused unless its step is newer.  One nullable
BigInteger column: NULL means no TOTP code has been accepted since this
change (or since the user re-enrolled).  Additive only; idempotent and
identical on SQLite and PostgreSQL.

Revision ID: q147mfatotpstep
Revises: q146childsizing
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q147mfatotpstep"
down_revision: Union[str, None] = "q146childsizing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_mfa_enrollment"
COLUMN = "last_totp_step"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None or COLUMN in have:
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is None or COLUMN not in have:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column(COLUMN)
