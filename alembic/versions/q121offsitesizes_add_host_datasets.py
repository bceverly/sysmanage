# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``backup_offsite_copy.host_datasets`` / ``host_datasets_at``: the storage
host's ZFS datasets and their sizes, as its agent last reported them (with
each bucket check and upload), so the settings show what adding one would
store and cost BEFORE it is added (ROADMAP 27.3).  Additive only;
idempotent and identical on SQLite and PostgreSQL.

Revision ID: q121offsitesizes
Revises: q120srcver
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q121offsitesizes"
down_revision: Union[str, None] = "q120srcver"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "backup_offsite_copy"
COLUMNS = (("host_datasets", sa.Text()), ("host_datasets_at", sa.DateTime()))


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
