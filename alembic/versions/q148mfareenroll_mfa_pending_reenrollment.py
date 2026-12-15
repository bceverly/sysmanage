# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""MFA re-enrollment: keep the old factor until the new one is confirmed.

Two nullable columns on ``user_mfa_enrollment``:

* ``pending_totp_secret_encrypted`` -- the new TOTP secret of a
  re-enrollment that has been started but not yet confirmed.  The live
  secret and backup codes stay in force until ``enroll/complete``
  verifies a code from the new secret.
* ``confirmed_at`` -- when the enrollment was confirmed with a first
  code.  A confirmed enrollment can only be replaced with the account
  password.  Every row that already exists when the column is added is
  marked confirmed (``enrolled_at``), so no existing second factor can be
  replaced without the password.

Additive only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q148mfareenroll
Revises: q147mfatotpstep
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q148mfareenroll"
down_revision: Union[str, None] = "q147mfatotpstep"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user_mfa_enrollment"
PENDING = "pending_totp_secret_encrypted"
CONFIRMED = "confirmed_at"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None:
        return
    if PENDING not in have:
        op.add_column(TABLE, sa.Column(PENDING, sa.Text(), nullable=True))
    if CONFIRMED not in have:
        op.add_column(TABLE, sa.Column(CONFIRMED, sa.DateTime(), nullable=True))
        # Only when the column is new: a re-run must not mark an
        # enrollment started since then as confirmed.
        op.execute(
            sa.text(
                "UPDATE user_mfa_enrollment SET confirmed_at = enrolled_at "
                "WHERE confirmed_at IS NULL"
            )
        )


def downgrade() -> None:
    have = _columns()
    if have is None:
        return
    drop = [column for column in (CONFIRMED, PENDING) if column in have]
    if not drop:
        return
    with op.batch_alter_table(TABLE) as batch:
        for column in drop:
            batch.drop_column(column)
