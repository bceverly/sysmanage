# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q150nfsdrop: the NFS-only columns go, idempotently and reversibly, and the
upgrade refuses while a target still uses NFS (ROADMAP 28.10, step 2)."""

import os
import sqlite3
import tempfile

import pytest

from tests.test_backup_rules_migration import _alembic

_POLICY = {"storage_client_address", "storage_nfs_path", "previous_nfs_path"}
_REACH = {"local_port", "peers_command_id", "seen_as", "nat_checked_at"}


def _columns(db_path, table):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM pragma_table_info(?)", (table,))
        return {row[0] for row in rows}
    finally:
        conn.close()


def _default(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA table_info(backup_target)").fetchall()
    finally:
        conn.close()
    return {row[1]: row[4] for row in rows}["transport"]


def _sql(db_path, statement):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(name="db_path")
def _db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    yield path
    os.unlink(path)


def test_the_nfs_columns_are_dropped_idempotently_and_reversibly(db_path):
    _alembic(["upgrade", "head"], db_path)
    assert not _POLICY & _columns(db_path, "backup_policy")
    assert not _REACH & _columns(db_path, "backup_reach")
    assert "proxy" in _default(db_path)
    _alembic(["stamp", "q149userlang"], db_path)
    _alembic(["upgrade", "head"], db_path)  # already gone: no error
    _alembic(["downgrade", "q149userlang"], db_path)
    assert _POLICY <= _columns(db_path, "backup_policy")
    assert _REACH <= _columns(db_path, "backup_reach")
    assert "nfs" in _default(db_path)
    _alembic(["upgrade", "head"], db_path)
    assert not _POLICY & _columns(db_path, "backup_policy")


def test_the_upgrade_refuses_while_a_target_uses_nfs(db_path):
    _alembic(["upgrade", "q149userlang"], db_path)
    _sql(
        db_path,
        "INSERT INTO backup_target "
        "(id, name, transport, host_mount_point, created_at, updated_at) "
        "VALUES ('00000000-0000-0000-0000-000000000001', 'nas-old', 'nfs', "
        "'/mnt/restate', '2026-12-01', '2026-12-01')",
    )
    with pytest.raises(Exception) as refused:
        _alembic(["upgrade", "head"], db_path)
    assert "nas-old" in str(refused.value)
    assert _POLICY <= _columns(db_path, "backup_policy")  # nothing changed
    _sql(db_path, "UPDATE backup_target SET transport = 'proxy'")
    _alembic(["upgrade", "head"], db_path)
    assert not _POLICY & _columns(db_path, "backup_policy")


def test_a_refusal_keeps_the_migrations_before_it(db_path):
    """Each migration commits on its own: a database several revisions
    behind keeps the ones before the refusal (q147-q149 here), so the pages
    used to clear the refusal work.  One transaction for the whole run rolled
    them all back on PostgreSQL (2026-12-17)."""
    _alembic(["upgrade", "q146childsizing"], db_path)
    _sql(
        db_path,
        "INSERT INTO backup_target "
        "(id, name, transport, host_mount_point, created_at, updated_at) "
        "VALUES ('00000000-0000-0000-0000-000000000002', 'nas-old', 'nfs', "
        "'/mnt/restate', '2026-12-01', '2026-12-01')",
    )
    with pytest.raises(Exception):
        _alembic(["upgrade", "head"], db_path)
    conn = sqlite3.connect(db_path)
    try:
        (version,) = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    finally:
        conn.close()
    assert version == "q149userlang"


def test_the_environment_commits_each_migration_on_its_own():
    """SQLite cannot show the difference (its DDL is not transactional), so
    pin the setting that makes PostgreSQL keep the earlier migrations."""
    from pathlib import Path

    source = Path("backend/persistence/alembic_partition_env.py").read_text(
        encoding="utf-8"
    )
    assert '"transaction_per_migration": True' in source


def test_the_refusal_names_what_the_ui_shows():
    """The steps name the page, tab, button and field as the English UI
    labels them (it once sent people to a "Backups > Targets" page that does
    not exist)."""
    import importlib.util
    import json
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "q150", "alembic/versions/q150nfsdrop_drop_nfs_only_columns.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    labels = json.loads(
        Path("frontend/public/locales/en/translation.json").read_text(encoding="utf-8")
    )["backups"]
    for label in (
        labels["title"],
        labels["tabs"]["storage"],
        labels["transport"]["switchToProxy"],
        labels["transport"]["host"].lower(),
    ):
        assert label in module.REFUSAL, label
