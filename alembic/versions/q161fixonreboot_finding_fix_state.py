# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A vulnerability finding whose fix is installed but not active yet
(2026-12-18).

* ``host_vulnerability_finding.fix_state``: NULL for an ordinary finding;
  ``on_reboot`` when the fix is already installed and takes effect at the
  next restart (today: a package of the RUNNING kernel while a newer
  installed kernel carries the fixed version).  Other "installed, needs a
  restart" states can use the same column later.
* ``host_vulnerability_finding.fix_installed``: what is installed that holds
  the fix (for a kernel, the newer kernel's release, e.g. ``7.0.0-48``).

Additive, both nullable.  Idempotent; identical on SQLite and PostgreSQL.

Revision ID: q161fixonreboot
Revises: q160scriptapproval
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q161fixonreboot"
down_revision: Union[str, None] = "q160scriptapproval"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "host_vulnerability_finding"


def _columns(bind) -> set:
    if TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(inspect(bind).get_table_names()):
        return
    have = _columns(bind)
    with op.batch_alter_table(TABLE) as batch:
        if "fix_state" not in have:
            batch.add_column(sa.Column("fix_state", sa.String(20), nullable=True))
        if "fix_installed" not in have:
            batch.add_column(sa.Column("fix_installed", sa.String(100), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if not have:
        return
    with op.batch_alter_table(TABLE) as batch:
        if "fix_installed" in have:
            batch.drop_column("fix_installed")
        if "fix_state" in have:
            batch.drop_column("fix_state")
