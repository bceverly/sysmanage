# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pinned provisioning bootstrap (ROADMAP 28.28).

The Pro+ provisioning engine's answer files fetched the agent bootstrap and
piped it to a root shell with nothing to check it against.  The engine now
renders the bootstrap when it renders the answer file, embeds its SHA-256 in
the answer file (the installer refuses a bootstrap with any other digest),
and serves exactly that bootstrap afterwards.  ``host_install_assignment.
bootstrap_pin`` keeps it between the two requests (several server workers
share no memory).  Additive only; idempotent and identical on SQLite and
PostgreSQL.

Revision ID: q145bootstrappin
Revises: q144debianapt
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q145bootstrappin"
down_revision: Union[str, None] = "q144debianapt"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host_install_assignment"
COLUMN = "bootstrap_pin"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is not None and COLUMN not in have:
        op.add_column(TABLE, sa.Column(COLUMN, sa.JSON(), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is not None and COLUMN in have:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
