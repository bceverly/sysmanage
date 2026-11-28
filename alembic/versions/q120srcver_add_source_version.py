# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""``software_package.source_version``: the version of the source package
each installed package was built from (Debian's ``${source:Version}``).

Debian and Ubuntu advisories name a SOURCE package and that source's fixed
version.  A binary can carry a version of its own (``libtalloc2`` is
``2:2.4.3+samba4.23.6+dfsg-1ubuntu2.2``, built from samba
``2:4.23.6+dfsg-1ubuntu2.2``), so comparing the binary's version with
samba's fix flagged a patched host as exposed.  Additive only; idempotent
and identical on SQLite and PostgreSQL.

Revision ID: q120srcver
Revises: q119kernelhygiene
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q120srcver"
down_revision: Union[str, None] = "q119kernelhygiene"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE, COLUMN = "software_package", "source_version"


def _columns():
    inspector = sa.inspect(op.get_bind())
    if TABLE not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(TABLE)}


def upgrade() -> None:
    columns = _columns()
    if columns is not None and COLUMN not in columns:
        op.add_column(TABLE, sa.Column(COLUMN, sa.String(255), nullable=True))


def downgrade() -> None:
    columns = _columns()
    if columns is not None and COLUMN in columns:
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
