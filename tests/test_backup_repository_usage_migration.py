# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q134repousage: ``backup_repository_usage`` is created idempotently, with
its unique (target, directory) key, and a downgrade removes it (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

TABLE = "backup_repository_usage"


def _sql(db_path, statement):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _tables(db_path):
    return {
        r[0] for r in _sql(db_path, "SELECT name FROM sqlite_master WHERE type='table'")
    }


def test_the_usage_table_is_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q133restatever"], db_path)
        assert TABLE not in _tables(db_path)
        _alembic(["upgrade", "q134repousage"], db_path)
        assert TABLE in _tables(db_path)
        columns = {r[1] for r in _sql(db_path, f"PRAGMA table_info({TABLE})")}
        assert {"target_id", "repo_dir", "bytes", "measured_at", "gone_at"} <= columns
        _sql(db_path, f"INSERT INTO {TABLE} (id, target_id, repo_dir, bytes, "
             "measured_at) VALUES ('a', 't', 'web-01', 5, '2026-12-04')")  # fmt: skip
        try:
            _sql(db_path, f"INSERT INTO {TABLE} (id, target_id, repo_dir, "
                 "measured_at) VALUES ('b', 't', 'web-01', '2026-12-04')")  # fmt: skip
            raise AssertionError("a second row for one repository was accepted")
        except sqlite3.IntegrityError:
            pass
        _alembic(["stamp", "q133restatever"], db_path)
        _alembic(["upgrade", "q134repousage"], db_path)  # already there: no error
        assert _sql(db_path, f"SELECT bytes FROM {TABLE}") == [(5,)]
        _alembic(["downgrade", "q133restatever"], db_path)
        assert TABLE not in _tables(db_path)
    finally:
        os.unlink(db_path)
