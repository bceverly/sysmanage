# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every enabled package source a host installs from (27.2, 2026-12-02).

``host.package_sources`` (JSON) / ``package_sources_at``: apt, dnf/yum and
zypper sources, the main archive and mirrors included, as the agent reports
them.  A restore drill's sandbox copy may reach these and nothing else; NULL
(an older agent) refuses the drill.  Additive; idempotent; SQLite and
PostgreSQL alike.

Revision ID: q130pkgsources
Revises: q129backuppool
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q130pkgsources"
down_revision: Union[str, None] = "q129backuppool"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_COLUMNS = (("package_sources", sa.Text), ("package_sources_at", sa.DateTime))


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
