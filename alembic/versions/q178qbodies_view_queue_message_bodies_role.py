# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The "View Queue Message Bodies" role (2026-12-23, Bryan).

Reading a failed queue message's body (commands, scripts, host details) used
to come with "Delete Queue Message".  It is now a role of its own, in the
Integration Management group beside Delete Queue Message: the list's metadata
stays open to every signed-in user, deleting still needs Delete Queue Message,
and secrets inside a body stay masked for everyone.

Granted to administrators and full holders
(backend/persistence/role_grants.py), and to every user who holds Delete
Queue Message today, so nobody loses the bodies they could see.

Additive.  Idempotent (a re-run adds no role and no grant); identical on
SQLite and PostgreSQL.  A tenant database (no role tables) is left alone.
The downgrade removes the role and its grants.

Revision ID: q178qbodies
Revises: q177malwarebudget
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from backend.persistence.role_grants import (
    grant_new_role_to_full_holders,
    grant_role_to_holders_of,
)

revision: str = "q178qbodies"
down_revision: Union[str, None] = "q177malwarebudget"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLE = "View Queue Message Bodies"
ROLE_DESCRIPTION = (
    "See the bodies of failed queue messages (commands, scripts and host "
    "details); secrets inside them stay masked"
)
DELETE_ROLE = "Delete Queue Message"
_INTEGRATION_GROUP_ID = "00000000-0000-0000-0000-000000000007"


def _has_role_tables(bind) -> bool:
    tables = set(inspect(bind).get_table_names())
    return {"security_roles", "user_security_roles", "user"} <= tables


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_role_tables(bind):
        return  # a tenant database: roles live with the registry
    existing = bind.execute(
        sa.text("SELECT COUNT(*) FROM security_roles WHERE name = :name"),
        {"name": ROLE},
    ).scalar()
    if not existing:
        is_sqlite = bind.dialect.name == "sqlite"
        id_ph = ":id" if is_sqlite else "CAST(:id AS uuid)"
        gid_ph = ":group_id" if is_sqlite else "CAST(:group_id AS uuid)"
        op.execute(
            # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants, no outside input
            sa.text(
                "INSERT INTO security_roles (id, name, description, group_id) "
                f"VALUES ({id_ph}, :name, :description, {gid_ph})"
            ).bindparams(
                id=str(uuid.uuid4()),
                name=ROLE,
                description=ROLE_DESCRIPTION,
                group_id=_INTEGRATION_GROUP_ID,
            )
        )
    grant_new_role_to_full_holders(bind, ROLE, new_roles=(ROLE,))
    grant_role_to_holders_of(bind, ROLE, DELETE_ROLE)


def downgrade() -> None:
    bind = op.get_bind()
    if not {"security_roles", "user_security_roles"} <= set(
        inspect(bind).get_table_names()
    ):
        return
    bind.execute(
        sa.text(
            "DELETE FROM user_security_roles WHERE role_id IN "
            "(SELECT id FROM security_roles WHERE name = :name)"
        ),
        {"name": ROLE},
    )
    bind.execute(
        sa.text("DELETE FROM security_roles WHERE name = :name"), {"name": ROLE}
    )
