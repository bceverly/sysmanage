# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q147mfatotpstep: user_mfa_enrollment gains a nullable last_totp_step;
a re-run is a no-op, and downgrade removes it (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic


def _columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA table_info(user_mfa_enrollment)").fetchall()
    finally:
        conn.close()
    return {row[1]: (row[2].upper(), row[3]) for row in rows}


def test_the_column_is_added_idempotently_and_removed_on_downgrade():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q146childsizing"], db_path)
        assert "last_totp_step" not in _columns(db_path)
        _alembic(["upgrade", "head"], db_path)
        # BIGINT, nullable (notnull flag 0): NULL means no code used yet.
        assert _columns(db_path)["last_totp_step"] == ("BIGINT", 0)
        _alembic(["stamp", "q146childsizing"], db_path)
        _alembic(["upgrade", "head"], db_path)  # already there: a no-op
        assert "last_totp_step" in _columns(db_path)
        _alembic(["downgrade", "q146childsizing"], db_path)
        assert "last_totp_step" not in _columns(db_path)
        _alembic(["stamp", "q147mfatotpstep"], db_path)
        _alembic(["downgrade", "q146childsizing"], db_path)  # already gone: a no-op
        assert "last_totp_step" not in _columns(db_path)
    finally:
        os.unlink(db_path)
