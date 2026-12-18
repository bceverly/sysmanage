# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Alerting and provisioning roles, API key lifetime, admin locks, audit
prune markers (ROADMAP 28.5, decisions of 2026-12-18).

* Two roles, granted to administrators and to every operator who already
  holds every other role (backend/persistence/role_grants.py):
  "Manage Alerting" (Integrations group: create, edit, delete and test
  notification channels -- each one makes the server call a URL) and
  "Manage Provisioning" (Host group: install sources, install assignments,
  discovered hosts, boot media, readiness installs and compute provisioning).
* ``api_key.expiry_backfilled``: an API key now lives at most a year.  Every
  key that is still live and has no expiry gets one a year from this
  upgrade, and the flag, so the API keys page can say where the date came
  from.
* ``user.locked_by_admin``: a lock an administrator set (Lock User) still
  stops the account's API keys; a lockout from failed sign-ins no longer
  does.  Existing locks with no failed attempts counted were set by hand
  (a manual lock zeroes the count) and are marked as such.
* ``audit_chain_marker``: what audit retention removed from the hash chain,
  signed with the chain key (backend/services/audit_chain.py).

Additive.  Idempotent; identical on SQLite and PostgreSQL.  A tenant
database (no role tables) gets only the columns and table it holds.

Revision ID: q158rolekeychain
Revises: q157secretsatrest
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op
from backend.persistence.role_grants import grant_new_role_to_full_holders

revision: str = "q158rolekeychain"
down_revision: Union[str, None] = "q157secretsatrest"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_HOST_GROUP_ID = "00000000-0000-0000-0000-000000000001"
_INTEGRATIONS_GROUP_ID = "00000000-0000-0000-0000-000000000007"
_ROLES = (
    (
        "Manage Alerting",
        "Create, edit, delete and test alert notification channels "
        "(webhook, Slack, Teams, email)",
        _INTEGRATIONS_GROUP_ID,
    ),
    (
        "Manage Provisioning",
        "Change install sources, install assignments and discovered hosts, "
        "make boot media, prepare provisioning hosts and provision new hosts",
        _HOST_GROUP_ID,
    ),
)
_ROLE_NAMES = tuple(name for name, _description, _group in _ROLES)
API_KEY_MAX_DAYS = 365
MARKER_TABLE = "audit_chain_marker"


def _tables(bind) -> set:
    return set(inspect(bind).get_table_names())


def _columns(bind, table: str) -> set:
    return {column["name"] for column in inspect(bind).get_columns(table)}


def _seed_roles(bind) -> None:
    if not {"security_roles", "user_security_roles", "user"} <= _tables(bind):
        return  # a tenant database: roles live with the registry
    is_sqlite = bind.dialect.name == "sqlite"
    id_ph = ":id" if is_sqlite else "CAST(:id AS uuid)"
    gid_ph = ":group_id" if is_sqlite else "CAST(:group_id AS uuid)"
    for name, description, group_id in _ROLES:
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
                    group_id=group_id,
                )
            )
    for name in _ROLE_NAMES:
        grant_new_role_to_full_holders(bind, name, new_roles=_ROLE_NAMES)


def _api_key_lifetime(bind) -> None:
    if "api_key" not in _tables(bind):
        return
    if "expiry_backfilled" not in _columns(bind, "api_key"):
        op.add_column(
            "api_key",
            sa.Column(
                "expiry_backfilled",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
    keys = sa.table(
        "api_key",
        sa.column("expires_at", sa.DateTime()),
        sa.column("revoked_at", sa.DateTime()),
        sa.column("expiry_backfilled", sa.Boolean()),
    )
    until = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        days=API_KEY_MAX_DAYS
    )
    bind.execute(
        keys.update()
        .where(keys.c.expires_at.is_(None), keys.c.revoked_at.is_(None))
        .values(expires_at=until, expiry_backfilled=True)
    )


def _admin_locks(bind) -> None:
    if "user" not in _tables(bind):
        return
    if "locked_by_admin" in _columns(bind, "user"):
        return
    op.add_column(
        "user",
        sa.Column(
            "locked_by_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    users = sa.table(
        "user",
        sa.column("is_locked", sa.Boolean()),
        sa.column("failed_login_attempts", sa.Integer()),
        sa.column("locked_by_admin", sa.Boolean()),
    )
    bind.execute(
        users.update()
        .where(
            users.c.is_locked.is_(True),
            sa.func.coalesce(users.c.failed_login_attempts, 0) == 0,
        )
        .values(locked_by_admin=True)
    )


def _marker_table(bind) -> None:
    if MARKER_TABLE in _tables(bind):
        return
    op.create_table(
        MARKER_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=True),
        sa.Column("through_seq", sa.BigInteger(), nullable=False),
        sa.Column("through_hash", sa.String(length=64), nullable=False),
        sa.Column("pruned_count", sa.Integer(), nullable=False),
        sa.Column("ranges", sa.JSON(), nullable=False),
        sa.Column("chain_key", sa.String(length=16), nullable=False),
        sa.Column("signature", sa.String(length=64), nullable=False),
    )


def upgrade() -> None:
    bind = op.get_bind()
    _seed_roles(bind)
    _api_key_lifetime(bind)
    _admin_locks(bind)
    _marker_table(bind)


def downgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if MARKER_TABLE in tables:
        op.drop_table(MARKER_TABLE)
    if "user" in tables and "locked_by_admin" in _columns(bind, "user"):
        with op.batch_alter_table("user") as batch:
            batch.drop_column("locked_by_admin")
    # Expiry dates given by the upgrade stay: a downgrade cannot tell an
    # operator's own date from one this migration wrote except by the flag.
    if "api_key" in tables and "expiry_backfilled" in _columns(bind, "api_key"):
        with op.batch_alter_table("api_key") as batch:
            batch.drop_column("expiry_backfilled")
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
