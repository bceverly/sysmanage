# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone, with restate's own listing and removal
(ROADMAP 28.24).

``backup_gone_repository`` gains ``copy_of`` (a host's off-site copy on
another target, kept with it), ``protected`` / ``sysmanage_protected``
(restate's word, and whether SysManage's own protect job ran),
``grants`` and ``host_short_id`` (how a found repository is identified),
and ``expiry_warned_until`` (the cloud copy's keep-until date last warned
about); ``backup_repository_scan`` gains ``partial``, ``leftovers`` and
``unreadable``.  Additive only; idempotent and identical on SQLite and
PostgreSQL.

Revision ID: q143goneagent
Revises: q142gonebackups
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q143goneagent"
down_revision: Union[str, None] = "q142gonebackups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GONE = "backup_gone_repository"
SCAN = "backup_repository_scan"
COPY_INDEX = "ix_backup_gone_repository_copy_of"


def _columns():
    return {
        GONE: (
            ("copy_of", GUID),
            ("protected", sa.Boolean),
            ("sysmanage_protected", sa.Boolean),
            ("grants", sa.Text),
            ("host_short_id", lambda: sa.String(8)),
            ("expiry_warned_until", sa.DateTime),
        ),
        SCAN: (
            ("partial", sa.Boolean),
            ("leftovers", sa.Text),
            ("unreadable", sa.Text),
        ),
    }


def _have(inspector, table):
    if table not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, columns in _columns().items():
        have = _have(inspector, table)
        if have is None:
            continue
        for name, kind in columns:
            if name not in have:
                op.add_column(table, sa.Column(name, kind(), nullable=True))
    have = _have(inspector, GONE)
    if have is not None:
        indexes = {index["name"] for index in inspector.get_indexes(GONE)}
        if COPY_INDEX not in indexes:
            op.create_index(COPY_INDEX, GONE, ["copy_of"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _have(inspector, GONE) is not None:
        indexes = {index["name"] for index in inspector.get_indexes(GONE)}
        if COPY_INDEX in indexes:
            op.drop_index(COPY_INDEX, table_name=GONE)
    for table, columns in _columns().items():
        have = _have(inspector, table)
        if have is None:
            continue
        drop = [name for name, _kind in columns if name in have]
        if drop:
            with op.batch_alter_table(table) as batch:
                for name in drop:
                    batch.drop_column(name)
