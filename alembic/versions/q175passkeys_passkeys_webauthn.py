# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Passkeys (WebAuthn / FIDO2): credentials, challenges, policy.

* ``user_passkey`` -- one row per registered passkey or security key.
* ``webauthn_challenge`` -- single-use, short-lived ceremony challenges.
* ``user_passkey_preference`` -- a user's opt-in to passwordless sign-in.
* four columns on ``mfa_settings``: the phishing-resistant MFA scope
  ("off" / "admins" / "everyone"), its grace period and start, and the
  server-wide passwordless policy ("allowed" / "required" / "forbidden").

Additive only; idempotent (every create and add is guarded) and identical
on SQLite and PostgreSQL.

Revision ID: q175passkeys
Revises: q174unsealescrow
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q175passkeys"
down_revision: Union[str, None] = "q174unsealescrow"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SETTINGS = "mfa_settings"
_USER_FK = "user.id"


def _guid():
    """The GUID column shape: UUID on PostgreSQL, String(36) elsewhere."""
    if op.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import (  # pylint: disable=import-outside-toplevel
            UUID,
        )

        return UUID(as_uuid=True)
    return sa.String(36)


def _create_passkey(guid) -> None:
    op.create_table(
        "user_passkey",
        sa.Column("id", guid, primary_key=True),
        sa.Column(
            "user_id",
            guid,
            sa.ForeignKey(_USER_FK, ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("credential_id", sa.String(1400), nullable=False),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("sign_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("transports", sa.JSON(), nullable=False),
        sa.Column("aaguid", sa.String(36), nullable=True),
        sa.Column("attestation_format", sa.String(32), nullable=True),
        sa.Column("attestation_object", sa.Text(), nullable=True),
        sa.Column(
            "backup_eligible", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("backed_up", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("discoverable", sa.Boolean(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("disabled_at", sa.DateTime(), nullable=True),
        sa.Column("disabled_reason", sa.String(40), nullable=True),
        sa.UniqueConstraint("credential_id", name="uq_user_passkey_credential_id"),
    )
    op.create_index("ix_user_passkey_user_id", "user_passkey", ["user_id"])


def _create_challenge(guid) -> None:
    op.create_table(
        "webauthn_challenge",
        sa.Column("id", guid, primary_key=True),
        sa.Column(
            "user_id",
            guid,
            sa.ForeignKey(_USER_FK, ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("challenge", sa.String(128), nullable=False),
        sa.Column("pending_jti", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_webauthn_challenge_user_id", "webauthn_challenge", ["user_id"])
    op.create_index(
        "ix_webauthn_challenge_expires_at", "webauthn_challenge", ["expires_at"]
    )


def _create_preference(guid) -> None:
    op.create_table(
        "user_passkey_preference",
        sa.Column(
            "user_id",
            guid,
            sa.ForeignKey(_USER_FK, ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "passwordless_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("grace_from", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


_SETTINGS_COLUMNS = (
    ("phishing_resistant_scope", lambda: sa.String(16), "off"),
    ("phishing_resistant_grace_days", sa.Integer, "14"),
    ("phishing_resistant_since", sa.DateTime, None),
    ("passwordless_policy", lambda: sa.String(16), "allowed"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    guid = _guid()
    if "user_passkey" not in tables:
        _create_passkey(guid)
    if "webauthn_challenge" not in tables:
        _create_challenge(guid)
    if "user_passkey_preference" not in tables:
        _create_preference(guid)
    if SETTINGS not in tables:
        return
    have = {column["name"] for column in inspector.get_columns(SETTINGS)}
    for name, kind, default in _SETTINGS_COLUMNS:
        if name in have:
            continue
        op.add_column(
            SETTINGS,
            sa.Column(
                name,
                kind(),
                nullable=default is None,
                server_default=default,
            ),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if SETTINGS in tables:
        have = {column["name"] for column in inspector.get_columns(SETTINGS)}
        drop = [name for name, _kind, _default in _SETTINGS_COLUMNS if name in have]
        if drop:
            with op.batch_alter_table(SETTINGS) as batch:
                for name in drop:
                    batch.drop_column(name)
    for table in ("user_passkey_preference", "webauthn_challenge", "user_passkey"):
        if table in tables:
            op.drop_table(table)
