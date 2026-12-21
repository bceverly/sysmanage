# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q170alerthostnull: an alert about the server itself (the secret store
unavailable, ROADMAP 28.5) has no host; idempotent, and the downgrade
restores NOT NULL only when every alert has a host."""

import os
import sqlite3
import tempfile
import uuid

from tests.test_cve_shared_partition_migration import _alembic


def _host_id_nullable(db_path):
    conn = sqlite3.connect(db_path)
    try:
        for row in conn.execute("PRAGMA table_info(alert)"):
            if row[1] == "host_id":
                return row[3] == 0
        raise AssertionError("alert.host_id not found")
    finally:
        conn.close()


def _insert_hostless_alert(db_path):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO alert (id, rule_id, host_id, severity, title, message, "
            "triggered_at, notification_sent) VALUES (?, NULL, NULL, 'high', "
            "'t', 'm', '2026-12-21 00:00:00', 0)",
            (str(uuid.uuid4()),),
        )
        conn.commit()
    finally:
        conn.close()


def test_host_id_becomes_nullable_and_back():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q169secretdeletes"], db_path)
        assert not _host_id_nullable(db_path)
        _alembic(["upgrade", "q170alerthostnull"], db_path)
        assert _host_id_nullable(db_path)
        _alembic(["downgrade", "q169secretdeletes"], db_path)
        assert not _host_id_nullable(db_path)
        # Running the upgrade twice is harmless.
        _alembic(["upgrade", "q170alerthostnull"], db_path)
        _alembic(["upgrade", "q170alerthostnull"], db_path)
        assert _host_id_nullable(db_path)
    finally:
        os.unlink(db_path)


def test_downgrade_keeps_nullable_while_a_server_alert_exists():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q170alerthostnull"], db_path)
        _insert_hostless_alert(db_path)
        _alembic(["downgrade", "q169secretdeletes"], db_path)
        assert _host_id_nullable(db_path)
    finally:
        os.unlink(db_path)
