# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secrets out of the database in clear (ROADMAP 28.5).

* ``secrets.vault_token``, ``graylog_integration_settings.api_token_vault_token``
  and ``grafana_integration_settings.api_key_vault_token`` held a copy of the
  server's own OpenBAO token (the ROOT token on most installs) in every row.
  Each secret row gets its own non-secret reference (``ref-<hex>``) instead,
  and the two integration settings are pointed at their secret's new
  reference.  The server never used the stored value as a credential after
  this release (backend/services/vault_service.py).
* ``ubuntu_pro_settings.master_key``, ``federation_sites.coordinator_outbound_bearer_token``
  and ``federation_coordinator.sync_bearer_token`` are credentials the server
  sends, so they are encrypted (backend/security/at_rest.py) rather than
  hashed.  The key comes from the server's configuration; without one the
  rows are left as they are, still readable, and are encrypted on their next
  write.

Data-only.  Idempotent (already-converted values are skipped) and identical on
SQLite and PostgreSQL.  The downgrade leaves the data converted: the old
values cannot be restored, and the previous release reads both shapes except
encrypted ones, so decrypt by hand before downgrading if needed.

Revision ID: q157secretsatrest
Revises: q156fleetrate
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q157secretsatrest"
down_revision: Union[str, None] = "q156fleetrate"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REF = "ref-"
_ENCRYPTED = (
    ("ubuntu_pro_settings", "master_key"),
    ("federation_sites", "coordinator_outbound_bearer_token"),
    ("federation_coordinator", "sync_bearer_token"),
)
# (settings table, its reference column, the secret's name, its type label)
_INTEGRATIONS = (
    (
        "graylog_integration_settings",
        "api_token_vault_token",
        "Graylog API Token",
        "API Token",
    ),
    (
        "grafana_integration_settings",
        "api_key_vault_token",
        "Grafana API Key",
        "API Key",
    ),
)


def _columns(bind, table):
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns(table)}


def _reference_secrets(bind) -> dict:
    """Give every secret row its own reference; returns old value -> the
    newest secret's new reference per (name, type), for the integrations."""
    if "vault_token" not in _columns(bind, "secrets"):
        return {}
    table = sa.table(
        "secrets",
        sa.column("id"),
        sa.column("name"),
        sa.column("secret_type"),
        sa.column("vault_token"),
        sa.column("created_at"),
    )
    newest = {}
    rows = bind.execute(
        sa.select(
            table.c.id, table.c.name, table.c.secret_type, table.c.vault_token
        ).order_by(table.c.created_at.asc())
    ).fetchall()
    for row in rows:
        reference = row.vault_token
        if not (reference or "").startswith(_REF):
            reference = f"{_REF}{uuid.uuid4().hex}"
            bind.execute(
                table.update().where(table.c.id == row.id).values(vault_token=reference)
            )
        newest[(row.name, row.secret_type)] = reference
    return newest


def _repoint_integrations(bind, newest: dict) -> None:
    for name, column, secret_name, label in _INTEGRATIONS:
        if column not in _columns(bind, name):
            continue
        table = sa.table(name, sa.column("id"), sa.column(column))
        for row in bind.execute(sa.select(table.c.id, table.c[column])).fetchall():
            value = row[1]
            if not value or value.startswith(_REF):
                continue
            bind.execute(
                table.update()
                .where(table.c.id == row.id)
                .values({column: newest.get((secret_name, label))})
            )


def _security_config():
    try:
        from backend.config import config  # pylint: disable=import-outside-toplevel

        return config.get_config().get("security", {})
    except Exception:  # pylint: disable=broad-exception-caught
        return {}


def _encrypt_columns(bind) -> None:
    from backend.security import at_rest  # pylint: disable=import-outside-toplevel

    security = _security_config()
    if not (security.get("at_rest_encryption_key") or security.get("jwt_secret")):
        print(
            "q157secretsatrest: no jwt_secret in the configuration; stored "
            "credentials stay as they are until their next write"
        )
        return
    for name, column in _ENCRYPTED:
        if column not in _columns(bind, name):
            continue
        table = sa.table(name, sa.column("id"), sa.column(column))
        for row in bind.execute(sa.select(table.c.id, table.c[column])).fetchall():
            value = row[1]
            if value is None or at_rest.is_encrypted(value):
                continue
            bind.execute(
                table.update()
                .where(table.c.id == row.id)
                .values({column: at_rest.encrypt(value, security)})
            )


def upgrade() -> None:
    bind = op.get_bind()
    _repoint_integrations(bind, _reference_secrets(bind))
    _encrypt_columns(bind)


def downgrade() -> None:
    """Nothing to undo: the old values are gone by design."""
