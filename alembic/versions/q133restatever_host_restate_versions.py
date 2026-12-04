# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""host: the restate and restate-proxy each host runs (2026-12-04).

The agent now reports both on every heartbeat and on Request Host Data, so
the Backups pages follow an upgrade without reconfiguring the host.  Before,
the server learned restate's version only from a backup run or a configure
reply, and restate-proxy's never.  NULL: not installed, or an older agent.
Additive; idempotent; SQLite and PostgreSQL alike.

Revision ID: q133restatever
Revises: q132avproducts
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q133restatever"
down_revision: Union[str, None] = "q132avproducts"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "host"
_COLUMNS = ("restate_version", "restate_proxy_version")


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    for name in _COLUMNS:
        if name not in have:
            op.add_column(TABLE, sa.Column(name, sa.String(64), nullable=True))


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    with op.batch_alter_table(TABLE) as batch:
        for name in _COLUMNS:
            if name in have:
                batch.drop_column(name)
