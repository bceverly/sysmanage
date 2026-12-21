# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An alert about the server itself has no host (ROADMAP 28.5, 2026-12-21).

The alerting engine's "secret store unavailable" condition alerts when
OpenBAO stays unreachable or sealed: a fact about the SysManage server, not
about any managed host.  ``alert.host_id`` was NOT NULL, so such an alert
could not be stored.  Every reader already treats a missing host as "no
host name" (the alert list and summary, the auto-update rollout check,
which filters by host).

Idempotent; safe on SQLite + PostgreSQL.  The downgrade restores NOT NULL
only when every alert has a host, and otherwise leaves the column as it is.

Revision ID: q170alerthostnull
Revises: q169secretdeletes
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q170alerthostnull"
down_revision: Union[str, None] = "q169secretdeletes"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "alert"
_COLUMN = "host_id"


def _guid_type():
    if op.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects import postgresql  # noqa: PLC0415

        return postgresql.UUID(as_uuid=True)
    return sa.String(length=36)


def _column():
    inspector = inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return None  # no alert table in this database
    return next(
        (c for c in inspector.get_columns(_TABLE) if c["name"] == _COLUMN), None
    )


def upgrade() -> None:
    column = _column()
    if column is None or column["nullable"]:
        return
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column(_COLUMN, existing_type=_guid_type(), nullable=True)


def downgrade() -> None:
    column = _column()
    if column is None or not column["nullable"]:
        return
    # Fixed module constants, no input: not an injection.
    query = f"SELECT COUNT(*) FROM {_TABLE} WHERE {_COLUMN} IS NULL"  # nosec B608
    # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
    hostless = op.get_bind().execute(sa.text(query)).scalar()
    if hostless:
        return  # server alerts would break the constraint: leave it nullable
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column(_COLUMN, existing_type=_guid_type(), nullable=False)
