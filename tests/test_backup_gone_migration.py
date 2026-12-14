# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q142gonebackups: backup_gone_repository, backup_repository_scan and
backup_policy.silent_notified_at are added idempotently and removed by a
downgrade (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic


def _schema(db_path):
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        columns = {r[1] for r in conn.execute("PRAGMA table_info(backup_policy)")}
    finally:
        conn.close()
    return tables, columns


def test_gone_backups_schema_is_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q142gonebackups"], db_path)
        tables, columns = _schema(db_path)
        assert {"backup_gone_repository", "backup_repository_scan"} <= tables
        assert "silent_notified_at" in columns
        _alembic(["stamp", "q141obsdpkgname"], db_path)
        _alembic(["upgrade", "q142gonebackups"], db_path)  # again: no error
        _alembic(["downgrade", "q141obsdpkgname"], db_path)
        tables, columns = _schema(db_path)
        assert "backup_gone_repository" not in tables
        assert "backup_repository_scan" not in tables
        assert "silent_notified_at" not in columns
    finally:
        os.unlink(db_path)
