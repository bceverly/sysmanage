# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup multi-tenancy (ROADMAP 27.4) migrations, on SQLite:

* tenant chain q129backuppool -- ``backup_target.pool_id``, ``backup_quota``,
  ``backup_usage_sample``;
* registry chain r11registry -- ``registry_backup_pool`` and
  ``registry_backup_pool_tenant``.

Each is idempotent (a re-run after a stamp is a no-op) and reversible."""

import contextlib
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _alembic(args, db_path, chain=None):
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_path}"}
    name = ["--name", chain] if chain else []
    result = None
    for _attempt in range(4):  # a negative rc is a signal-kill flake
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *name, *args],
            cwd=_REPO_ROOT, env=env, capture_output=True, text=True, check=False,
        )  # fmt: skip
        if result.returncode >= 0:
            break
    assert result.returncode == 0, f"alembic {args} failed:\n{result.stderr}"


def _tables(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        return {
            r[1] for r in conn.execute("SELECT * FROM pragma_table_info(?)", (table,))
        }
    finally:
        conn.close()


@contextlib.contextmanager
def _database():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        yield db_path
    finally:
        with contextlib.suppress(OSError):
            os.unlink(db_path)


def test_the_tenant_migration_is_idempotent_and_reversible():
    with _database() as db_path:
        _alembic(["upgrade", "head"], db_path)
        assert {"backup_quota", "backup_usage_sample"} <= _tables(db_path)
        assert "pool_id" in _columns(db_path, "backup_target")
        assert {
            "quota_bytes",
            "min_keep_last",
            "alert_percent",
            "grace_days",
            "over_since",
            "notified_state",
        } <= _columns(db_path, "backup_quota")
        _alembic(["stamp", "q128cloudkinds"], db_path)
        _alembic(["upgrade", "head"], db_path)  # everything exists: a no-op
        _alembic(["downgrade", "q128cloudkinds"], db_path)
        assert not {"backup_quota", "backup_usage_sample"} & _tables(db_path)
        assert "pool_id" not in _columns(db_path, "backup_target")
        _alembic(["upgrade", "head"], db_path)
        assert "pool_id" in _columns(db_path, "backup_target")


def test_the_registry_migration_is_idempotent_and_reversible():
    pools = {"registry_backup_pool", "registry_backup_pool_tenant"}
    with _database() as db_path:
        _alembic(["upgrade", "head"], db_path, chain="registry")
        assert pools <= _tables(db_path)
        assert {"namespace", "storage_path", "target_id", "removal_choice"} <= _columns(
            db_path, "registry_backup_pool_tenant"
        )
        _alembic(["stamp", "r10registry"], db_path, chain="registry")
        _alembic(["upgrade", "head"], db_path, chain="registry")  # a no-op
        _alembic(["downgrade", "r10registry"], db_path, chain="registry")
        assert not pools & _tables(db_path)
        _alembic(["upgrade", "head"], db_path, chain="registry")
        assert pools <= _tables(db_path)
