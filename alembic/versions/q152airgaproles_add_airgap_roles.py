# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""air-gap roles (ROADMAP 28.5, "Air-gap roles")

Every air-gap route (keys, bundles, collection schedules, collector runs,
import device, repository ingest, compliance buckets, agent mirrors) checked
only for a login.  Three roles, in the bootstrap database, Package group:

* "View Air-Gap" -- see bundles, schedules, runs, the import drive, ingest
  runs, the local repositories and the trusted collector keys.
* "Manage Air-Gap Collection" -- the collector side: schedules, one-shot
  runs, the next disc, media and bundle builds and downloads.
* "Manage Air-Gap Repository" -- the repository side: choose the import
  drive, ingest from it, trust or remove collector keys, agent mirrors.

Granted to administrators and to every operator who already holds every
other role (backend/persistence/role_grants.py), so nobody who could use the
air-gap pages before the upgrade loses them.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q152airgaproles
Revises: q151fleet4eyes
"""

import uuid
from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from backend.persistence.role_grants import grant_new_role_to_full_holders

revision: str = "q152airgaproles"
down_revision: Union[str, None] = "q151fleet4eyes"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_PACKAGE_GROUP_ID = "00000000-0000-0000-0000-000000000002"
_ROLES = (
    (
        "View Air-Gap",
        "See air-gap bundles, collection schedules and runs, the import drive, "
        "ingest runs, local repositories and trusted collector keys",
    ),
    (
        "Manage Air-Gap Collection",
        "Run the air-gap collector: schedules, collection runs, media and "
        "bundle builds and downloads",
    ),
    (
        "Manage Air-Gap Repository",
        "Run the air-gap repository: import drive, ingest, trusted collector "
        "keys and agent mirrors",
    ),
)
_ROLE_NAMES = tuple(name for name, _description in _ROLES)


def _has_role_tables(bind) -> bool:
    tables = set(inspect(bind).get_table_names())
    return {"security_roles", "user_security_roles", "user"} <= tables


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_role_tables(bind):
        return  # a tenant database: roles live with the registry
    is_sqlite = bind.dialect.name == "sqlite"
    id_ph = ":id" if is_sqlite else "CAST(:id AS uuid)"
    gid_ph = ":group_id" if is_sqlite else "CAST(:group_id AS uuid)"
    for name, description in _ROLES:
        existing = bind.execute(
            sa.text("SELECT COUNT(*) FROM security_roles WHERE name = :name"),
            {"name": name},
        ).scalar()
        if not existing:
            op.execute(
                # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
                sa.text(
                    "INSERT INTO security_roles (id, name, description, group_id) "
                    f"VALUES ({id_ph}, :name, :description, {gid_ph})"
                ).bindparams(
                    id=str(uuid.uuid4()),
                    name=name,
                    description=description,
                    group_id=_PACKAGE_GROUP_ID,
                )
            )
    for name in _ROLE_NAMES:
        grant_new_role_to_full_holders(bind, name, new_roles=_ROLE_NAMES)


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if not {"security_roles", "user_security_roles"} <= tables:
        return
    for name in _ROLE_NAMES:
        op.execute(
            sa.text(
                "DELETE FROM user_security_roles WHERE role_id IN "
                "(SELECT id FROM security_roles WHERE name = :name)"
            ).bindparams(name=name)
        )
        op.execute(
            sa.text("DELETE FROM security_roles WHERE name = :name").bindparams(
                name=name
            )
        )
