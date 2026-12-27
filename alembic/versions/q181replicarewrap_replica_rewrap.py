# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An off-site copy brought onto the post-quantum key (ROADMAP 28.18, 2026-12-26)

Tenant data.  ``backup_replica`` gains ``rewrap_requested_at``,
``rewrap_done``, ``rewrap_staged`` and ``rewrap_checked_at``: after its
source's rekey, an administrator asks for the copy to be brought across
(restate 6.0.0.10 ``copy_rewrap``); the source storage host copies each
snapshot again, the copy's storage host puts in place what its proxy staged,
and a du and a keyless check confirm it (backup_rekey_replica).

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q181replicarewrap
Revises: q180rekeyoffsite
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q181replicarewrap"
down_revision: Union[str, None] = "q180rekeyoffsite"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "backup_replica"
_COLUMNS = (
    ("rewrap_requested_at", sa.DateTime),
    ("rewrap_done", sa.Text),
    ("rewrap_staged", sa.Integer),
    ("rewrap_checked_at", sa.DateTime),
)


def _columns():
    insp = inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return None
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    present = _columns()
    if present is None:
        return
    for name, kind in _COLUMNS:
        if name not in present:
            op.add_column(_TABLE, sa.Column(name, kind(), nullable=True))


def downgrade() -> None:
    present = _columns()
    if present is None:
        return
    gone = [name for name, _kind in _COLUMNS if name in present]
    if gone:
        with op.batch_alter_table(_TABLE) as batch:
            for name in gone:
                batch.drop_column(name)
