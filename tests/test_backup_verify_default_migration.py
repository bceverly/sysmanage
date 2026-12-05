# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q135verifyon: every backup policy never given a verification cadence is
verified monthly; one turned off (0), one with its own cadence and the
SysManage server's own policy are left alone; a second run changes nothing
(SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

BEFORE = "q134repousage"


def _sql(db_path, statement, params=()):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _policy(db_path, pid, verify, server_preset=False):
    """A backup_policy row: every NOT NULL column without a default filled."""
    values = {
        "id": pid,
        "verify_interval_days": verify,
        "server_preset": int(server_preset),
    }
    for _cid, name, kind, notnull, default, _pk in _sql(
        db_path, "PRAGMA table_info(backup_policy)"
    ):
        if name in values or not notnull or default is not None:
            continue
        kind = (kind or "").upper()
        values[name] = (
            0
            if any(word in kind for word in ("INT", "BOOL"))
            else (
                "2026-12-05 00:00:00"
                if "DATE" in kind or "TIME" in kind
                else f"{name}-{pid}"
            )
        )
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    _sql(
        db_path,
        f"INSERT INTO backup_policy ({names}) VALUES ({marks})",
        tuple(values.values()),
    )


def _cadences(db_path):
    return dict(_sql(db_path, "SELECT id, verify_interval_days FROM backup_policy"))


def test_unset_policies_are_verified_monthly_and_nothing_else_changes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", BEFORE], db_path)
        _policy(db_path, "never-set", None)
        _policy(db_path, "turned-off", 0)
        _policy(db_path, "weekly", 7)
        _policy(db_path, "server", None, server_preset=True)
        _alembic(["upgrade", "head"], db_path)
        expected = {"never-set": 30, "turned-off": 0, "weekly": 7, "server": None}
        assert _cadences(db_path) == expected
        _alembic(["stamp", BEFORE], db_path)
        _alembic(["upgrade", "head"], db_path)  # a second run changes nothing
        assert _cadences(db_path) == expected
        _alembic(["downgrade", BEFORE], db_path)  # leaves the cadences alone
        assert _cadences(db_path) == expected
    finally:
        os.unlink(db_path)
