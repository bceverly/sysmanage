# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""CVE refresh interval: automatic, from the threat model (2026-12-04)

``interval_automatic`` true means the server sets the CVE refresh interval
from the threat models (``backend/vulnerability/cve_refresh_interval.py``):
every 4 hours for an exposed, targeted or regulated estate, 12 for an exposed
one, 24 otherwise.  An operator who picks an interval switches it off.

An existing install whose interval is not the old default of 24 hours chose
it by hand (production: 1 hour), so it keeps that choice: automatic only where
the interval is still 24.

Idempotent; safe on SQLite + PostgreSQL.

Revision ID: s21cveauto
Revises: s20advfrom
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "s21cveauto"
down_revision: Union[str, None] = "s20advfrom"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "shared_cve_refresh_settings"
_COLUMN = "interval_automatic"


def upgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()
    if _TABLE not in tables:
        return
    columns = {c["name"] for c in inspect(bind).get_columns(_TABLE)}
    if _COLUMN in columns:
        return
    with op.batch_alter_table(_TABLE) as batch:
        batch.add_column(
            sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.true())
        )
    settings = sa.table(
        _TABLE,
        sa.column("refresh_interval_hours", sa.Integer()),
        sa.column(_COLUMN, sa.Boolean()),
    )
    bind.execute(
        settings.update()
        .where(settings.c.refresh_interval_hours != 24)
        .values({_COLUMN: False})
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _TABLE not in inspect(bind).get_table_names():
        return
    columns = {c["name"] for c in inspect(bind).get_columns(_TABLE)}
    if _COLUMN not in columns:
        return
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
