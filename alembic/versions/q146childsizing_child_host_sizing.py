# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Child host sizing (ROADMAP 28.32).

The create dialog now asks for a child host's vCPUs, memory and virtual disk
size, and the server keeps what was asked for on the ``host_child`` row so the
child host list can show it afterwards.  Three nullable integer columns:
NULL means "not set" (a host created before this change, a WSL instance whose
resources belong to the parent, or an LXD container left without a limit).
Additive only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q146childsizing
Revises: q145bootstrappin
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q146childsizing"
down_revision: Union[str, None] = "q145bootstrappin"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host_child"
COLUMNS = ("configured_cpus", "configured_memory_mb", "configured_disk_gb")


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None:
        return
    for name in COLUMNS:
        if name not in have:
            op.add_column(TABLE, sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is None:
        return
    to_drop = [name for name in COLUMNS if name in have]
    if not to_drop:
        return
    with op.batch_alter_table(TABLE) as batch:
        for name in to_drop:
            batch.drop_column(name)
