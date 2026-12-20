# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""s26vendorstatus (shared) and q162vendorstatus (tenant): the vendor's own
status of an unfixed CVE (Canonical's needs-triage, pending, ...) on the
catalog row and on the host's finding; additive, idempotent, and the
downgrades drop them (2026-12-20)."""

import os
import tempfile

import sqlalchemy as sa

from tests.test_cve_shared_partition_migration import _alembic

COLUMNS = {"vendor_status", "vendor_status_detail"}


def _columns(db_path, table):
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        return {column["name"] for column in sa.inspect(engine).get_columns(table)}
    finally:
        engine.dispose()


def _round_trip(chain, before, after, table):
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic([*chain, "upgrade", before], db_path)
        assert not COLUMNS & _columns(db_path, table)
        _alembic([*chain, "upgrade", after], db_path)
        assert COLUMNS <= _columns(db_path, table)
        _alembic([*chain, "upgrade", after], db_path)  # idempotent
        _alembic([*chain, "downgrade", before], db_path)
        assert not COLUMNS & _columns(db_path, table)
        _alembic([*chain, "upgrade", after], db_path)
        assert COLUMNS <= _columns(db_path, table)
    finally:
        os.unlink(db_path)


def test_the_catalog_status_columns_come_and_go():
    _round_trip(
        ["--name", "shared"],
        "s25nvdkeyatrest",
        "s26vendorstatus",
        "shared_package_vulnerability",
    )


def test_the_finding_status_columns_come_and_go():
    _round_trip([], "q161fixonreboot", "q162vendorstatus", "host_vulnerability_finding")
