# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``backup_target.max_concurrent_verify``: how many full-read verifications
may run at once against one storage host (default 1; ROADMAP 28.20, found in
production 2026-12-05 when five fell due together and each crawled at
0.3 MB/s).  Additive only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q139verifyconcurrency
Revises: q138agentpqkey
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q139verifyconcurrency"
down_revision: Union[str, None] = "q138agentpqkey"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "backup_target"
COLUMN = "max_concurrent_verify"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is not None and COLUMN not in have:
        op.add_column(
            TABLE,
            sa.Column(COLUMN, sa.Integer(), nullable=False, server_default="1"),
        )


def downgrade() -> None:
    have = _columns()
    if have is not None and COLUMN in have:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
