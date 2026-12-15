# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q149userlang: ``user`` gains a nullable ``preferred_language``; existing
users keep NULL (the server's language), a re-run is a no-op, and downgrade
removes it (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic


def _sql(db_path, statement, params=()):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _columns(db_path):
    rows = _sql(db_path, 'PRAGMA table_info("user")')
    return {row[1]: (row[2].upper(), row[3]) for row in rows}


def test_column_is_added_idempotently_and_removed():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q148mfareenroll"], db_path)
        _sql(
            db_path,
            'INSERT INTO "user" (id, active, userid, hashed_password, is_locked, '
            "failed_login_attempts, is_admin, created_at, updated_at) VALUES "
            "('u1', 1, 'a@example.com', 'x', 0, 0, 0, '2026-01-01', '2026-01-01')",
        )
        _alembic(["upgrade", "head"], db_path)
        assert _columns(db_path)["preferred_language"] == ("VARCHAR(16)", 0)
        assert _sql(db_path, 'SELECT preferred_language FROM "user"') == [(None,)]
        # A re-run over an existing column changes nothing.
        _sql(db_path, "UPDATE \"user\" SET preferred_language = 'de'")
        _alembic(["stamp", "q148mfareenroll"], db_path)
        _alembic(["upgrade", "head"], db_path)
        assert _sql(db_path, 'SELECT preferred_language FROM "user"') == [("de",)]
        _alembic(["downgrade", "q148mfareenroll"], db_path)
        assert "preferred_language" not in _columns(db_path)
        _alembic(["stamp", "q149userlang"], db_path)
        _alembic(["downgrade", "q148mfareenroll"], db_path)  # already gone
        assert "preferred_language" not in _columns(db_path)
        assert _sql(db_path, 'SELECT userid FROM "user"') == [("a@example.com",)]
    finally:
        os.unlink(db_path)
