# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q78cloudbackup: the three iCloud Photos tables and the Manage Cloud Backups
role are created, a re-run is a no-op, and a downgrade removes both (SQLite;
the PostgreSQL path differs only in the CAST of role ids).  q79cloudnodelete:
every account's deletion setting is switched off, and stays off on a re-run."""

import contextlib
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TABLES = {"cloud_backup_enable", "cloud_backup_account", "cloud_backup_run"}
_ROLES = {"Manage Cloud Backups"}
_PREVIOUS = "q77ossbackupkeys"


def _alembic(args, db_path):
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}"}
    result = None
    for _attempt in range(4):  # a negative rc is a signal-kill flake
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=_REPO_ROOT, env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode >= 0:
            break
    assert result.returncode == 0, f"alembic {args} failed:\n{result.stderr}"


def _state(db_path):
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        roles = set()
        if "security_roles" in tables:
            roles = {r[0] for r in conn.execute("SELECT name FROM security_roles")}
        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        columns = set()
        if "cloud_backup_account" in tables:
            columns = {
                r[1] for r in conn.execute("PRAGMA table_info(cloud_backup_account)")
            }
        return tables & _TABLES, roles & _ROLES, indexes, columns
    finally:
        conn.close()


def test_the_migration_is_idempotent_and_reversible():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        tables, roles, indexes, columns = _state(db_path)
        assert tables == _TABLES and roles == _ROLES
        assert "ix_cloud_backup_run_status" in indexes
        assert "ix_cloud_backup_enable_target_id" in indexes
        # The password itself has no column: only its OpenBAO path does.
        assert "password_ref" in columns and "password" not in columns
        _alembic(["stamp", _PREVIOUS], db_path)
        _alembic(["upgrade", "head"], db_path)  # everything exists: a no-op
        conn = sqlite3.connect(db_path)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM security_roles "
                "WHERE name = 'Manage Cloud Backups'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert count == 1
        _alembic(["downgrade", _PREVIOUS], db_path)
        tables, roles, _indexes, _columns = _state(db_path)
        assert tables == set() and roles == set()
        _alembic(["upgrade", "head"], db_path)
        assert _state(db_path)[0] == _TABLES
    finally:
        with contextlib.suppress(OSError):
            os.unlink(db_path)


def _auto_delete_values(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return [
            r[0] for r in conn.execute("SELECT auto_delete FROM cloud_backup_account")
        ]
    finally:
        conn.close()


def test_no_deletion_setting_survives_the_upgrade():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q78cloudbackup"], db_path)
        conn = sqlite3.connect(db_path)
        try:
            for name, on in (("on", 1), ("off", 0)):
                conn.execute(
                    "INSERT INTO cloud_backup_account "
                    "(id, target_id, apple_id, display_name, dir_name, auto_delete) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (name, "t", f"{name}@example.com", name, name, on),
                )
            conn.commit()
        finally:
            conn.close()
        _alembic(["upgrade", "head"], db_path)
        assert _auto_delete_values(db_path) == [0, 0]
        # Expand-contract: the column stays this release (a later one drops it).
        assert "auto_delete" in _state(db_path)[3]
        _alembic(["stamp", "q78cloudbackup"], db_path)
        _alembic(["upgrade", "head"], db_path)  # already off: a no-op
        assert _auto_delete_values(db_path) == [0, 0]
        _alembic(["downgrade", "q78cloudbackup"], db_path)
        assert _auto_delete_values(db_path) == [0, 0]
    finally:
        with contextlib.suppress(OSError):
            os.unlink(db_path)


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {
            r[1] for r in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))
        }
    finally:
        conn.close()


def test_kinds_arrive_and_go_idempotently():
    """q128cloudkinds (27.5): the kind table, the app-specific password's
    path (never the password), a run's kind and released secrets, Enable's
    other tools -- a re-run a no-op, a downgrade removing exactly them."""
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        kind = _columns(db_path, "cloud_backup_kind")
        assert {"kind", "secret_ref", "export_host_id", "session_created_at"} <= kind
        account = _columns(db_path, "cloud_backup_account")
        assert "app_password_ref" in account and "app_password" not in account
        assert {"kind", "released_secrets"} <= _columns(db_path, "cloud_backup_run")
        assert "tools" in _columns(db_path, "cloud_backup_enable")
        indexes = _state(db_path)[2]
        assert "ix_cloud_backup_kind_account_kind" in indexes
        _alembic(["stamp", "q127cleanuppolicy"], db_path)
        _alembic(["upgrade", "head"], db_path)  # everything exists: a no-op
        _alembic(["downgrade", "q127cleanuppolicy"], db_path)
        assert _columns(db_path, "cloud_backup_kind") == set()
        assert "app_password_ref" not in _columns(db_path, "cloud_backup_account")
        assert "kind" not in _columns(db_path, "cloud_backup_run")
        assert "password_ref" in _columns(db_path, "cloud_backup_account")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(db_path)
