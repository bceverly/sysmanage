# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q148mfareenroll: user_mfa_enrollment gains nullable
pending_totp_secret_encrypted + confirmed_at; existing rows are marked
confirmed, a re-run is a no-op (and confirms nothing new), and downgrade
removes both (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

ROW_USER = "11111111-1111-4111-8111-111111111111"


def _sql(db_path, statement, params=()):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _columns(db_path):
    rows = _sql(db_path, "PRAGMA table_info(user_mfa_enrollment)")
    return {row[1]: (row[2].upper(), row[3]) for row in rows}


def _insert(db_path, row_id, user_id):
    _sql(
        db_path,
        "INSERT INTO user_mfa_enrollment (id, user_id, totp_secret_encrypted, "
        "backup_codes_hashed, enrolled_at) VALUES (?, ?, 'enc', '[]', "
        "'2026-01-02 03:04:05')",
        (row_id, user_id),
    )


def test_columns_are_added_backfilled_idempotently_and_removed():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q147mfatotpstep"], db_path)
        _insert(db_path, "a" * 32, ROW_USER)
        _alembic(["upgrade", "head"], db_path)
        columns = _columns(db_path)
        assert columns["pending_totp_secret_encrypted"] == ("TEXT", 0)
        assert columns["confirmed_at"] == ("DATETIME", 0)
        # An enrollment that existed before is treated as confirmed, so
        # replacing it needs the password.
        assert _sql(db_path, "SELECT confirmed_at FROM user_mfa_enrollment") == [
            ("2026-01-02 03:04:05",)
        ]
        # A first enrollment started after the upgrade is not confirmed,
        # and a re-run must not confirm it.
        _sql(db_path, "DELETE FROM user_mfa_enrollment")
        _insert(db_path, "b" * 32, ROW_USER)
        _alembic(["stamp", "q147mfatotpstep"], db_path)
        _alembic(["upgrade", "head"], db_path)
        assert _sql(db_path, "SELECT confirmed_at FROM user_mfa_enrollment") == [
            (None,)
        ]
        _alembic(["downgrade", "q147mfatotpstep"], db_path)
        columns = _columns(db_path)
        assert "pending_totp_secret_encrypted" not in columns
        assert "confirmed_at" not in columns
        _alembic(["stamp", "q148mfareenroll"], db_path)
        _alembic(["downgrade", "q147mfatotpstep"], db_path)  # already gone
        assert "confirmed_at" not in _columns(db_path)
    finally:
        os.unlink(db_path)
