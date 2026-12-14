# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBSD errata are on by default (28.16 G20, security on by default): in
the registry, on a new settings row, and on an existing row (s23advopenbsd)."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing

from backend.advisory import advisory_sources
from backend.persistence.models.advisory import _default_advisory_sources
from tests.test_cve_shared_partition_migration import _alembic


def test_openbsd_errata_are_enabled_by_default():
    assert advisory_sources.ADVISORY_SOURCES["openbsd"]["enabled_by_default"]
    assert "openbsd" in advisory_sources.default_enabled_sources()


def test_a_new_settings_row_takes_every_default_feed():
    assert _default_advisory_sources() == advisory_sources.default_enabled_sources()


def _sources(db_path):
    with closing(sqlite3.connect(db_path)) as conn:
        return [
            json.loads(r[0])
            for r in conn.execute(
                "SELECT enabled_sources FROM shared_advisory_refresh_settings"
            )
        ]


def test_an_existing_row_gains_the_missing_default_feeds_once():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["--name", "shared", "upgrade", "s22mirrorcat"], db_path)
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                "INSERT INTO shared_advisory_refresh_settings (id, enabled, "
                "refresh_interval_hours, enabled_sources, created_at, updated_at) "
                "VALUES ('r1', 1, 24, ?, '2026-12-13', '2026-12-13')",
                (json.dumps(["ubuntu", "redhat", "suse", "debian", "freebsd"]),),
            )
            conn.commit()
        _alembic(["--name", "shared", "upgrade", "s23advopenbsd"], db_path)
        _alembic(["--name", "shared", "stamp", "s22mirrorcat"], db_path)
        _alembic(["--name", "shared", "upgrade", "s23advopenbsd"], db_path)
        assert _sources(db_path) == [
            [
                "ubuntu",
                "redhat",
                "suse",
                "debian",
                "freebsd",
                "fedora",
                "alpine",
                "openbsd",
            ]
        ]
    finally:
        os.unlink(db_path)


def test_lifecycle_registry_names_the_missing_products():
    from backend.os_lifecycle.os_lifecycle_sources import product_slug  # noqa: PLC0415

    expected = {
        "amzn": "amazon-linux",
        "ol": "oracle-linux",
        "alpine": "alpine-linux",
        "openbsd": "openbsd",
        "netbsd": "netbsd",
        "centos-stream": "centos-stream",
        "windows-server": "windows-server",
        "sles": "sles",
    }
    for name, slug in expected.items():
        assert product_slug("endoflife.date", name) == slug
