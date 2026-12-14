# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""add_reset_user_password_role

Revision ID: f62d8480a38c
Revises: 54fcacb0e742
Create Date: 2025-10-03 16:59:29.555910

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f62d8480a38c"
down_revision: Union[str, None] = "54fcacb0e742"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Detect database type
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    uuid_cast = "" if is_sqlite else "::uuid"

    # Add the Reset User Password role to the User group
    # nosemgrep: formatted-sql-query, sqlalchemy-execute-raw-query -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
    op.execute(f"""
        INSERT INTO security_roles (id, name, description, group_id) VALUES
        ('10000000-0000-0000-0000-000000000036'{uuid_cast}, 'Reset User Password', 'Reset user passwords', '00000000-0000-0000-0000-000000000004'{uuid_cast})
    """)


def downgrade() -> None:
    # Detect database type
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    uuid_cast = "" if is_sqlite else "::uuid"

    # Remove the Reset User Password role
    # nosemgrep: formatted-sql-query, sqlalchemy-execute-raw-query -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
    op.execute(f"""
        DELETE FROM security_roles WHERE id = '10000000-0000-0000-0000-000000000036'{uuid_cast}
    """)
