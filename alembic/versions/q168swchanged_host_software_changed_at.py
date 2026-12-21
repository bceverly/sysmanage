# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""When a host's software inventory last CHANGED (2026-12-21).

* ``host.software_changed_at``: stamped only when a software report adds or
  removes rows.  ``software_updated_at`` stays "when the host last reported"
  (the Software tab and the advisor's evidence age read it).  The
  vulnerability scan tick used ``software_updated_at`` as "the packages
  changed", so every hourly report rescanned every host: on prod that kept
  one CPU core busy and slowed every page.

Additive, nullable, no backfill: NULL means "no change recorded since this
migration", which the tick ignores (the package rows' own ``updated_at`` and
the daily rescan still apply).  Idempotent; identical on SQLite and
PostgreSQL.

Revision ID: q168swchanged
Revises: q167automationdb
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q168swchanged"
down_revision: Union[str, None] = "q167automationdb"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "host"
COLUMN = "software_changed_at"


def _columns(bind) -> set:
    if TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if not have or COLUMN in have:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column(COLUMN, sa.DateTime(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if COLUMN not in _columns(bind):
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column(COLUMN)
