# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q175passkeys: the passkey tables and the four mfa_settings policy columns
are created, a re-run is a no-op, existing settings keep working with the
defaults, and downgrade removes everything (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

TABLES = ("user_passkey", "webauthn_challenge", "user_passkey_preference")
COLUMNS = (
    "phishing_resistant_scope",
    "phishing_resistant_grace_days",
    "phishing_resistant_since",
    "passwordless_policy",
)


def _sql(db_path, statement):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _tables(db_path):
    return {row[0] for row in _sql(db_path, "SELECT name FROM sqlite_master")}


def _settings_columns(db_path):
    return {row[1] for row in _sql(db_path, "PRAGMA table_info(mfa_settings)")}


def test_tables_and_columns_are_added_idempotently_and_removed():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q174unsealescrow"], db_path)
        _alembic(["upgrade", "q175passkeys"], db_path)
        assert set(TABLES) <= _tables(db_path)
        assert set(COLUMNS) <= _settings_columns(db_path)
        # The seeded settings row reads the defaults.
        assert _sql(
            db_path,
            "SELECT phishing_resistant_scope, phishing_resistant_grace_days, "
            "passwordless_policy FROM mfa_settings",
        ) == [("off", 14, "allowed")]
        # A re-run changes nothing and does not fail.
        _alembic(["stamp", "q174unsealescrow"], db_path)
        _alembic(["upgrade", "q175passkeys"], db_path)
        assert set(TABLES) <= _tables(db_path)
        _alembic(["downgrade", "q174unsealescrow"], db_path)
        assert not set(TABLES) & _tables(db_path)
        assert not set(COLUMNS) & _settings_columns(db_path)
        # Downgrading again (already gone) is a no-op.
        _alembic(["stamp", "q175passkeys"], db_path)
        _alembic(["downgrade", "q174unsealescrow"], db_path)
        assert not set(TABLES) & _tables(db_path)
    finally:
        os.unlink(db_path)


def _preference_columns(db_path):
    return {
        row[1] for row in _sql(db_path, "PRAGMA table_info(user_passkey_preference)")
    }


def test_q176_adds_and_removes_the_passkey_backup_codes_column():
    """q176passkeycodes: backup codes for passkey users without an
    authenticator app; idempotent both ways."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q175passkeys"], db_path)
        assert "backup_codes_hashed" not in _preference_columns(db_path)
        _alembic(["upgrade", "q176passkeycodes"], db_path)
        assert "backup_codes_hashed" in _preference_columns(db_path)
        _alembic(["stamp", "q175passkeys"], db_path)
        _alembic(["upgrade", "q176passkeycodes"], db_path)
        assert "backup_codes_hashed" in _preference_columns(db_path)
        _alembic(["downgrade", "q175passkeys"], db_path)
        assert "backup_codes_hashed" not in _preference_columns(db_path)
        _alembic(["stamp", "q176passkeycodes"], db_path)
        _alembic(["downgrade", "q175passkeys"], db_path)
        assert "backup_codes_hashed" not in _preference_columns(db_path)
    finally:
        os.unlink(db_path)
