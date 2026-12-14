# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q143goneagent: the gone-backup record's copy, protect, grant, layout and
expiry columns and the scan's partial / leftovers / unreadable are added
idempotently and removed by a downgrade (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

GONE = {"copy_of", "protected", "sysmanage_protected", "grants", "host_short_id",
        "expiry_warned_until"}  # fmt: skip
SCAN = {"partial", "leftovers", "unreadable"}


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {
            r[1] for r in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))
        }
    finally:
        conn.close()


def test_gone_agent_columns_are_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q143goneagent"], db_path)
        assert GONE <= _columns(db_path, "backup_gone_repository")
        assert SCAN <= _columns(db_path, "backup_repository_scan")
        _alembic(["stamp", "q142gonebackups"], db_path)
        _alembic(["upgrade", "q143goneagent"], db_path)  # again: no error
        _alembic(["downgrade", "q142gonebackups"], db_path)
        assert not GONE & _columns(db_path, "backup_gone_repository")
        assert not SCAN & _columns(db_path, "backup_repository_scan")
    finally:
        os.unlink(db_path)
