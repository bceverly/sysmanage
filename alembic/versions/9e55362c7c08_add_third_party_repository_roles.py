# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""add_third_party_repository_roles

Revision ID: 9e55362c7c08
Revises: 74b6aab99736
Create Date: 2025-10-06 15:10:54.103659

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e55362c7c08"
down_revision: Union[str, None] = "74b6aab99736"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Detect database type
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    uuid_cast = "" if is_sqlite else "::uuid"

    # Add Third-Party Repository roles to the Package group
    # Using role IDs 42-43 to continue the sequence
    # nosemgrep: formatted-sql-query, sqlalchemy-execute-raw-query -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
    op.execute(f"""
        INSERT INTO security_roles (id, name, description, group_id) VALUES
        ('10000000-0000-0000-0000-000000000042'{uuid_cast}, 'Add Third-Party Repository', 'Add third-party repositories to hosts', '00000000-0000-0000-0000-000000000002'{uuid_cast}),
        ('10000000-0000-0000-0000-000000000043'{uuid_cast}, 'Delete Third-Party Repository', 'Delete third-party repositories from hosts', '00000000-0000-0000-0000-000000000002'{uuid_cast})
    """)


def downgrade() -> None:
    # Detect database type
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    uuid_cast = "" if is_sqlite else "::uuid"

    # Remove the Third-Party Repository roles
    # nosemgrep: formatted-sql-query, sqlalchemy-execute-raw-query -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
    op.execute(f"""
        DELETE FROM security_roles WHERE id IN (
            '10000000-0000-0000-0000-000000000042'{uuid_cast},
            '10000000-0000-0000-0000-000000000043'{uuid_cast}
        )
    """)
