# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""shared-state roles (ROADMAP 28.5, "Role checks on remaining shared-state
routes")

Routes that change state every operator shares checked only for a login.
Seven roles, in the bootstrap database:

* "Send Broadcast" (Host) -- send one message to every agent (POST
  /broadcast).
* "Manage Agent Configuration" (Host) -- push logging, WebSocket and server
  connection settings to agents (/config/*).
* "Manage Server Settings" (Settings) -- the server's settings, server role,
  federation role, agent certificate mode, trusted federation peers and the
  test email.
* "Manage Repository Mirrors" (Package) -- repository mirrors, their
  platform configurations, snaps and images, the mirror settings and the
  default mirror per platform.
* "Manage Package Profiles" (Package) -- package profiles and the
  compliance checks run against them.
* "Manage Report Templates" (Reports) -- report templates and the report
  branding (name, colors, logo).
* "Manage Dynamic Secrets" (Secrets) -- issue, revoke and reconcile dynamic
  secret leases.

Granted to administrators and to every operator who already holds every
other role (backend/persistence/role_grants.py), so nobody who could use
these pages before the upgrade loses them.

The Settings group's id was claimed by two old migrations (a1b2c3d4e5f6 and
c8e3dd36373c both use ...0010), so it is looked up by name; a database
without it puts the role in the Security group.

Additive. Idempotent; safe on SQLite + PostgreSQL.  A tenant database (no
role tables) is left alone.

Revision ID: q154sharedroles
Revises: q153clmroles
"""

import uuid
from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from backend.persistence.role_grants import grant_new_role_to_full_holders

revision: str = "q154sharedroles"
down_revision: Union[str, None] = "q153clmroles"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_HOST = "00000000-0000-0000-0000-000000000001"
_PACKAGE = "00000000-0000-0000-0000-000000000002"
_SECRETS = "00000000-0000-0000-0000-000000000003"
_REPORTS = "00000000-0000-0000-0000-000000000006"
_SECURITY = "00000000-0000-0000-0000-000000000009"
_SETTINGS = "Settings"  # looked up by name, see the docstring

_ROLES = (
    ("Send Broadcast", "Send one message to every agent", _HOST),
    (
        "Manage Agent Configuration",
        "Push logging, WebSocket and server connection settings to agents",
        _HOST,
    ),
    (
        "Manage Server Settings",
        "Change the server settings, server role, federation role, agent "
        "certificate mode and trusted federation peers, and send a test email",
        _SETTINGS,
    ),
    (
        "Manage Repository Mirrors",
        "Create, edit, sync, snapshot, restore and delete repository mirrors, "
        "their platform configurations, snaps and images, and the default "
        "mirrors",
        _PACKAGE,
    ),
    (
        "Manage Package Profiles",
        "Create, edit and delete package profiles and check hosts against them",
        _PACKAGE,
    ),
    (
        "Manage Report Templates",
        "Create, edit and delete report templates and change the report branding",
        _REPORTS,
    ),
    (
        "Manage Dynamic Secrets",
        "Issue, revoke and reconcile dynamic secret leases",
        _SECRETS,
    ),
)
_ROLE_NAMES = tuple(name for name, _description, _group in _ROLES)


def _has_role_tables(bind) -> bool:
    tables = set(inspect(bind).get_table_names())
    return {"security_roles", "user_security_roles", "user"} <= tables


def _group_id(bind, group: str) -> str:
    if group != _SETTINGS:
        return group
    if "security_role_groups" not in set(inspect(bind).get_table_names()):
        return _SECURITY
    found = bind.execute(
        sa.text("SELECT id FROM security_role_groups WHERE name = :name"),
        {"name": _SETTINGS},
    ).scalar()
    return str(found) if found is not None else _SECURITY


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_role_tables(bind):
        return  # a tenant database: roles live with the registry
    is_sqlite = bind.dialect.name == "sqlite"
    id_ph = ":id" if is_sqlite else "CAST(:id AS uuid)"
    gid_ph = ":group_id" if is_sqlite else "CAST(:group_id AS uuid)"
    for name, description, group in _ROLES:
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
                    group_id=_group_id(bind, group),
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
