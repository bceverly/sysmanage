# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Why a host's agent connections are being refused (agent mutual TLS).

A host whose agent presented a client certificate the server refuses (issued
to another host, not issued by this server, replaced, expired, or none where
one is required) used to show only as "down", with the reason in the agent's
own log.  Two columns on ``host`` record it so the Hosts list and the host
page can say why:

* ``certificate_refused_reason`` -- the verdict of the last refusal
  (wrong_host, untrusted, revoked, expired, required);
* ``certificate_refused_at`` -- when it was last recorded (refreshed at most
  hourly; both are cleared by the next accepted connection).

Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q182certrefusal
Revises: q181replicarewrap
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q182certrefusal"
down_revision: Union[str, None] = "q181replicarewrap"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "host"
_COLUMNS = (
    ("certificate_refused_reason", sa.String(32)),
    ("certificate_refused_at", sa.DateTime()),
)


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return  # the bootstrap database: no tenant tables
    existing = {c["name"] for c in inspector.get_columns(_TABLE)}
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return
    existing = {c["name"] for c in inspector.get_columns(_TABLE)}
    with op.batch_alter_table(_TABLE) as batch:
        for name in reversed([column[0] for column in _COLUMNS]):
            if name in existing:
                batch.drop_column(name)
