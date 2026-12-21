# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Mac's volume owner credential (2026-12-20, Bryan).

* ``host_volume_owner``: per host, the volume owner's account name, who set
  it and when, when it was last sent, and the OpenBAO path of the password.
  The password itself is only ever in OpenBAO.  A tenant table, like hosts.
* The "Manage Volume Owner Passwords" role (Package group, beside Apply Host
  OS Upgrade): set, replace and remove a Mac's volume owner password.
  Granted to administrators and to every operator who already holds every
  other role (backend/persistence/role_grants.py).

Additive.  Idempotent; identical on SQLite and PostgreSQL.  A tenant
database (no role tables) gets only the table.  The downgrade drops the
table and the role.

Revision ID: q164volowner
Revises: q163avengine
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from backend.persistence.role_grants import grant_new_role_to_full_holders

revision: str = "q164volowner"
down_revision: Union[str, None] = "q163avengine"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host_volume_owner"
ROLE = "Manage Volume Owner Passwords"
ROLE_DESCRIPTION = (
    "Set, replace and remove the volume owner password Apple Silicon Macs "
    "need to install macOS updates and upgrades"
)
_PACKAGE_GROUP_ID = "00000000-0000-0000-0000-000000000002"


def _tables(bind) -> set:
    return set(inspect(bind).get_table_names())


def _guid(bind):
    if bind.dialect.name == "postgresql":
        # pylint: disable-next=import-outside-toplevel
        from sqlalchemy.dialects.postgresql import UUID

        return UUID(as_uuid=True)
    return sa.String(36)


def _seed_role(bind) -> None:
    if not {"security_roles", "user_security_roles", "user"} <= _tables(bind):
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
                group_id=_PACKAGE_GROUP_ID,
            )
        )
    grant_new_role_to_full_holders(bind, ROLE, new_roles=(ROLE,))


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in _tables(bind):
        op.create_table(
            TABLE,
            sa.Column("host_id", _guid(bind), primary_key=True),
            sa.Column("username", sa.String(255), nullable=False),
            sa.Column("vault_path", sa.String(500), nullable=False),
            sa.Column("set_at", sa.DateTime(), nullable=False),
            sa.Column("set_by", sa.String(255), nullable=True),
            sa.Column("last_sent_at", sa.DateTime(), nullable=True),
        )
    _seed_role(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if TABLE in _tables(bind):
        op.drop_table(TABLE)
    if {"security_roles", "user_security_roles"} <= _tables(bind):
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
