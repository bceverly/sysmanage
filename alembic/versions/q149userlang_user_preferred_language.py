# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Remember each user's UI language for mail sent outside a request.

One nullable column on ``user``: ``preferred_language``, a shipped locale
code ("de", "zh_CN").  The server fills it in when a signed-in request
carries a supported language that differs from the stored one; NULL means
the server's language, which is what every existing user gets until they
next use the UI.

Additive only; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q149userlang
Revises: q148mfareenroll
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q149userlang"
down_revision: Union[str, None] = "q148mfareenroll"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "user"
COLUMN = "preferred_language"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    have = _columns()
    if have is None or COLUMN in have:
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.String(length=16), nullable=True))


def downgrade() -> None:
    have = _columns()
    if have is None or COLUMN not in have:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column(COLUMN)
