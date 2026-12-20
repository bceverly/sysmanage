# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the vendor has got to with a finding that has no fix (2026-12-20).

* ``host_vulnerability_finding.vendor_status``: the catalog row's vendor
  status at scan time (Canonical's tracker: "needs-triage", "needed",
  "pending", "deferred", "ignored"), shown beside "No fix yet"; NULL when
  the finding has a fix or no status is known.
* ``host_vulnerability_finding.vendor_status_detail``: the deferred-to date,
  or "end-of-life".

Additive, both nullable.  Idempotent; identical on SQLite and PostgreSQL.

Revision ID: q162vendorstatus
Revises: q161fixonreboot
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q162vendorstatus"
down_revision: Union[str, None] = "q161fixonreboot"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "host_vulnerability_finding"
COLUMNS = (("vendor_status", 20), ("vendor_status_detail", 100))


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
        for name, length in COLUMNS:
            if name not in have:
                batch.add_column(sa.Column(name, sa.String(length), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if not have:
        return
    with op.batch_alter_table(TABLE) as batch:
        for name, _length in reversed(COLUMNS):
            if name in have:
                batch.drop_column(name)
