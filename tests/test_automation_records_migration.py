# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q167automationdb: the automation engine's scripts, runs and schedules in
the database, and a held run's OpenBAO reference (ROADMAP 28.5, 2026-12-21);
idempotent, and the downgrade takes them away again."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic

TABLES = {
    "automation_script",
    "automation_script_version",
    "automation_execution",
    "automation_schedule",
}


def _tables(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        return {r[0] for r in rows}
    finally:
        conn.close()


def _approval_columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(script_run_approval)")}
    finally:
        conn.close()


def test_the_tables_and_the_reference_come_and_go():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q166secretsdigest"], db_path)
        assert not TABLES & _tables(db_path)
        assert "secret_ref" not in _approval_columns(db_path)
        _alembic(["upgrade", "q167automationdb"], db_path)
        assert TABLES <= _tables(db_path)
        assert "secret_ref" in _approval_columns(db_path)
        _alembic(["downgrade", "q166secretsdigest"], db_path)
        assert not TABLES & _tables(db_path)
        assert "secret_ref" not in _approval_columns(db_path)
    finally:
        os.unlink(db_path)


def test_a_half_applied_upgrade_finishes():
    """Re-run after a table already exists (an interrupted upgrade)."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q166secretsdigest"], db_path)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "CREATE TABLE automation_schedule (id VARCHAR(36) PRIMARY KEY)"
            )
            conn.execute("ALTER TABLE script_run_approval ADD COLUMN secret_ref TEXT")
            conn.commit()
        finally:
            conn.close()
        _alembic(["upgrade", "q167automationdb"], db_path)
        assert TABLES <= _tables(db_path)
    finally:
        os.unlink(db_path)
