# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q172backuppqsign: the post-quantum signer on backup_target and the rekey
steps on backup_policy are added idempotently and removed by a downgrade
(SQLite)."""

import os
import tempfile

from tests.test_backup_rules_migration import _alembic
from tests.test_backup_signing_migration import _columns

TARGET = {"sign_pq_public_key", "sign_pq_fingerprint", "sign_pq_key_ref"}
POLICY = {"rekey_requested_at", "rekey_checked_at", "rekey_undo_dropped_at"}
BEFORE = "q171fedreqnonce"


def _present(db_path):
    return TARGET <= _columns(db_path, "backup_target") and POLICY <= _columns(
        db_path, "backup_policy"
    )


def test_the_pq_signer_and_rekey_columns_are_idempotent_and_reversible():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert _present(db_path)
        _alembic(["stamp", BEFORE], db_path)
        _alembic(["upgrade", "head"], db_path)
        assert _present(db_path)
        _alembic(["downgrade", BEFORE], db_path)
        assert not TARGET & _columns(db_path, "backup_target")
        assert not POLICY & _columns(db_path, "backup_policy")
        _alembic(["upgrade", "head"], db_path)
        assert _present(db_path)
    finally:
        os.unlink(db_path)
