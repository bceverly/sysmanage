# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q169secretdeletes: the automation secret deletes OpenBAO refused, kept to
retry (ROADMAP 28.5, 2026-12-21); idempotent, and the downgrade takes the
table away again."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic

TABLE = "automation_secret_delete"


def _tables(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        return {r[0] for r in rows}
    finally:
        conn.close()


def _indexes(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM pragma_index_list(?)", (TABLE,))
        return {r[0] for r in rows}
    finally:
        conn.close()


def test_the_table_comes_and_goes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q168swchanged"], db_path)
        assert TABLE not in _tables(db_path)
        _alembic(["upgrade", "q169secretdeletes"], db_path)
        assert TABLE in _tables(db_path)
        assert {
            "uq_automation_secret_delete_ref",
            "ix_automation_secret_delete_due",
        } <= _indexes(db_path)
        _alembic(["downgrade", "q168swchanged"], db_path)
        assert TABLE not in _tables(db_path)
    finally:
        os.unlink(db_path)


def test_a_half_applied_upgrade_finishes():
    """Re-run after the table already exists without its indexes."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q168swchanged"], db_path)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                f"CREATE TABLE {TABLE} (id VARCHAR(36) PRIMARY KEY, "
                "secret_ref VARCHAR(512) NOT NULL, created_at DATETIME NOT NULL, "
                "attempts INTEGER NOT NULL, next_attempt_at DATETIME NOT NULL, "
                "warned BOOLEAN NOT NULL)"
            )
            conn.commit()
        finally:
            conn.close()
        _alembic(["upgrade", "q169secretdeletes"], db_path)
        assert "ix_automation_secret_delete_due" in _indexes(db_path)
    finally:
        os.unlink(db_path)
