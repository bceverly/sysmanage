# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``host.agent_pq_key``: the agent's own ML-DSA-87 public key (base64),
recorded from its first valid proof; once set, /agent/auth needs a proof from
it (ROADMAP 28.4, backend/security/agent_pq_auth.py).  Additive only;
idempotent and identical on SQLite and PostgreSQL.

Revision ID: q138agentpqkey
Revises: q137pqchannel
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q138agentpqkey"
down_revision: Union[str, None] = "q137pqchannel"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host"
COLUMN = "agent_pq_key"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is not None and COLUMN not in have:
        op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is not None and COLUMN in have:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
