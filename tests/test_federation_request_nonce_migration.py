# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q171fedreqnonce: the shared memory of accepted federation request nonces
(ROADMAP 28.4); idempotent both ways, and the primary key refuses a
nonce twice (what makes the claim atomic across workers)."""

import os
import sqlite3
import tempfile

import pytest

from tests.test_cve_shared_partition_migration import _alembic


def _tables_and_indexes(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT type, name FROM sqlite_master").fetchall()
    finally:
        conn.close()
    return {name for _type, name in rows}


def test_table_created_dropped_and_idempotent():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q170alerthostnull"], db_path)
        assert "federation_request_nonce" not in _tables_and_indexes(db_path)
        _alembic(["upgrade", "q171fedreqnonce"], db_path)
        names = _tables_and_indexes(db_path)
        assert "federation_request_nonce" in names
        assert "ix_federation_request_nonce_expires_at" in names
        _alembic(["downgrade", "q170alerthostnull"], db_path)
        assert "federation_request_nonce" not in _tables_and_indexes(db_path)
        _alembic(["downgrade", "q170alerthostnull"], db_path)
        _alembic(["upgrade", "q171fedreqnonce"], db_path)
        _alembic(["upgrade", "q171fedreqnonce"], db_path)
        assert "federation_request_nonce" in _tables_and_indexes(db_path)
    finally:
        os.unlink(db_path)


def test_a_nonce_is_stored_only_once():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q171fedreqnonce"], db_path)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute(
                "INSERT INTO federation_request_nonce (nonce, expires_at) VALUES ('n', 1)"
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO federation_request_nonce (nonce, expires_at) "
                    "VALUES ('n', 2)"
                )
        finally:
            conn.close()
    finally:
        os.unlink(db_path)
