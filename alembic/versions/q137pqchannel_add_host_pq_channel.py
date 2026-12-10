# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``host.pq_channel``: whether the agent's live connection runs the
post-quantum channel (ROADMAP 28.23) -- "authenticated" or "none", as the
server observed it.  Additive only; idempotent and identical on SQLite and
PostgreSQL.

Revision ID: q137pqchannel
Revises: q136tlsgroup
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q137pqchannel"
down_revision: Union[str, None] = "q136tlsgroup"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host"
COLUMN = "pq_channel"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is not None and COLUMN not in have:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(16), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is not None and COLUMN in have:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
