# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The filesystem that is too small to take an update (2026-12-01).

``host.disk_update_short_mount`` / ``disk_update_short_free`` /
``disk_update_short_need``: the first filesystem an update writes to whose
free space is under the agent's update floor.  t480 refused 64 updates for a
root with 280 MB free while its fullest disk was 79 % used, so the 90 %
"nearly full" warning never showed; the UI now warns on what the agent will
refuse.

Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q124updatefloor
Revises: q123agentactivity
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q124updatefloor"
down_revision: Union[str, None] = "q123agentactivity"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_COLUMNS = (
    ("disk_update_short_mount", lambda: sa.String(255)),
    ("disk_update_short_free", sa.BigInteger),
    ("disk_update_short_need", sa.BigInteger),
)


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if "host" not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns("host")}
    for column, kind in _COLUMNS:
        if column not in have:
            op.add_column("host", sa.Column(column, kind(), nullable=True))


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if "host" not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns("host")}
    with op.batch_alter_table("host") as batch:
        for column, _kind in _COLUMNS:
            if column in have:
                batch.drop_column(column)
