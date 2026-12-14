# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q145bootstrappin: host_install_assignment.bootstrap_pin is added, a re-run
is a no-op, a downgrade removes it (SQLite); the model never serializes it."""

import os
import sqlite3
import tempfile

from backend.persistence.models.provisioning import HostInstallAssignment
from tests.test_backup_rules_migration import _alembic


def _columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA table_info(host_install_assignment)").fetchall()
    finally:
        conn.close()
    return {row[1] for row in rows}


def test_the_column_is_added_idempotently_and_removed():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert "bootstrap_pin" in _columns(db_path)
        _alembic(["stamp", "q144debianapt"], db_path)
        _alembic(["upgrade", "head"], db_path)  # again: no error
        _alembic(["downgrade", "q144debianapt"], db_path)
        assert "bootstrap_pin" not in _columns(db_path)
        _alembic(["downgrade", "q144debianapt"], db_path)  # nothing to do
        _alembic(["upgrade", "head"], db_path)
        assert "bootstrap_pin" in _columns(db_path)
    finally:
        os.unlink(db_path)


def test_the_pinned_bootstrap_is_never_serialized():
    row = HostInstallAssignment(
        mac_address="aa:bb:cc:dd:ee:ff",
        bootstrap_pin={"token_sha256": "x", "script": "enrollment_token: secret"},
    )
    assert "bootstrap_pin" not in row.to_dict()
    assert "secret" not in repr(row.to_dict())
