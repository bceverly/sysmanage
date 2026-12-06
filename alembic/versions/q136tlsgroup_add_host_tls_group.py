# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``host.tls_group`` / ``tls_library``: the key exchange the agent's
connection negotiated and the TLS library it uses (post-quantum, 28.18), so
the server can list the hosts still on classical key exchange.  Additive
only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q136tlsgroup
Revises: q135verifyon
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q136tlsgroup"
down_revision: Union[str, None] = "q135verifyon"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host"
COLUMNS = (("tls_group", sa.String(64)), ("tls_library", sa.String(128)))


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None:
        return
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column(TABLE, sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is None:
        return
    gone = [name for name, _kind in COLUMNS if name in have]
    if gone:
        with op.batch_alter_table(TABLE) as batch:
            for name in gone:
                batch.drop_column(name)
