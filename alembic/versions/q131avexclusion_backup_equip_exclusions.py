# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""backup_equip: what Equip did about antivirus scanning (2026-12-02).

``defender_exclusion``: on Windows, Microsoft Defender's process exclusion
for restate after a good Equip -- added, present, blocked, failed or
no_defender (NULL: not Windows, or an older agent).
``antivirus_exclusions`` (JSON list of ``{"product", "status"}``): the other
products the host reported, each manual or not_supported.  Additive;
idempotent; SQLite and PostgreSQL alike.

Revision ID: q131avexclusion
Revises: q130pkgsources
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q131avexclusion"
down_revision: Union[str, None] = "q130pkgsources"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "backup_equip"
_COLUMNS = (
    ("defender_exclusion", lambda: sa.String(16)),
    ("antivirus_exclusions", sa.Text),
)


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    for column, kind in _COLUMNS:
        if column not in have:
            op.add_column(TABLE, sa.Column(column, kind(), nullable=True))


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    with op.batch_alter_table(TABLE) as batch:
        for column, _kind in _COLUMNS:
            if column in have:
                batch.drop_column(column)
