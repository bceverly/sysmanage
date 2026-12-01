# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Whether a host's reboot stops at a disk passphrase prompt (2026-12-01).

``host.boot_unlock_required`` / ``boot_unlock_method`` /
``boot_unlock_checked_at``: reported by the agent with its reboot status.
t14 (LUKS) was rebooted from the UI and stayed down at the passphrase
prompt until someone reached its console; the UI now asks first.

Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q125bootunlock
Revises: q124updatefloor
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q125bootunlock"
down_revision: Union[str, None] = "q124updatefloor"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_COLUMNS = (
    ("boot_unlock_required", sa.Boolean),
    ("boot_unlock_method", lambda: sa.String(32)),
    ("boot_unlock_checked_at", sa.DateTime),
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
