# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``host.agent_activity`` / ``agent_activity_at``: what the agent is
running for the server and what waits behind it, from its heartbeat, so an
update queued behind a long malware scan shows as waiting, not stuck.
Additive only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q123agentactivity
Revises: q122malshared
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q123agentactivity"
down_revision: Union[str, None] = "q122malshared"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host"
COLUMNS = (("agent_activity", sa.Text()), ("agent_activity_at", sa.DateTime()))


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None:
        return
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is None:
        return
    gone = [name for name, _kind in COLUMNS if name in have]
    if gone:
        with op.batch_alter_table(TABLE) as batch:
            for name in gone:
                batch.drop_column(name)
