# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q139verifyconcurrency: backup_target.max_concurrent_verify is added
idempotently (existing targets get 1) and removed by a downgrade (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic


def _columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA table_info(backup_target)").fetchall()
    finally:
        conn.close()
    return {row[1] for row in rows}


def test_max_concurrent_verify_is_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q138agentpqkey"], db_path)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO backup_target (id, name, host_mount_point, max_concurrent,"
            " seal_mode, created_at, updated_at) VALUES ('t1', 'NAS', '/mnt/b',"
            " 2, 'none', '2026-12-10', '2026-12-10')"
        )
        conn.commit()
        conn.close()
        _alembic(
            ["upgrade", "q149userlang"], db_path
        )  # q150nfsdrop refuses NFS targets
        conn = sqlite3.connect(db_path)
        value = conn.execute(
            "SELECT max_concurrent_verify FROM backup_target WHERE id = 't1'"
        ).fetchone()[0]
        conn.close()
        assert value == 1  # an existing target runs one at a time
        _alembic(["stamp", "q138agentpqkey"], db_path)
        _alembic(
            ["upgrade", "q149userlang"], db_path
        )  # q150nfsdrop refuses NFS targets
        assert "max_concurrent_verify" in _columns(db_path)
        _alembic(["downgrade", "q138agentpqkey"], db_path)
        assert "max_concurrent_verify" not in _columns(db_path)
    finally:
        os.unlink(db_path)
