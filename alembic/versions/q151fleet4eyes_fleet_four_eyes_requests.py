# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide commands: a held request need not name one host.

``backup_restore_request`` holds every kind of four-eyes request (restores,
rebuilds, clones, removals and now fleet-wide commands: a broadcast, a bulk
update, an OS upgrade or a fleet job aimed at more hosts than the tenant's
threshold).  A fleet command is aimed at many hosts, so its row has no single
``host_id``: the column becomes nullable.  The hosts it is aimed at are in the
request's ``body``, exactly as asked.

Idempotent; safe on SQLite + PostgreSQL.  The downgrade removes the requests
that name no host (fleet commands, which an older server cannot perform) and
makes the column NOT NULL again.

Revision ID: q151fleet4eyes
Revises: q150nfsdrop
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q151fleet4eyes"
down_revision: Union[str, None] = "q150nfsdrop"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "backup_restore_request"
_COLUMN = "host_id"


def _guid_type(bind):
    if bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import (  # pylint: disable=import-outside-toplevel
            UUID,
        )

        return UUID(as_uuid=True)
    return sa.String(36)


def _nullable(inspector) -> Union[bool, None]:
    """Is ``host_id`` nullable now, or None without the table."""
    if _TABLE not in inspector.get_table_names():
        return None
    for column in inspector.get_columns(_TABLE):
        if column["name"] == _COLUMN:
            return bool(column["nullable"])
    return None


def _set_nullable(bind, nullable: bool) -> None:
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column(
            _COLUMN,
            existing_type=_guid_type(bind),
            existing_nullable=not nullable,
            nullable=nullable,
        )


def upgrade() -> None:
    bind = op.get_bind()
    if _nullable(inspect(bind)) is False:
        _set_nullable(bind, True)


def downgrade() -> None:
    bind = op.get_bind()
    if _nullable(inspect(bind)) is True:
        bind.execute(
            sa.text(
                f"DELETE FROM {_TABLE} WHERE {_COLUMN} IS NULL"
            )  # nosec B608  # fixed table and column names
        )
        _set_nullable(bind, False)
