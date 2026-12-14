# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Current releases in the mirror version catalog (s22mirrorcat, 28.16 G16):
the rows come and go idempotently, and each pattern matches the release
string its own distribution reports -- and not a sibling's."""

import os
import re
import sqlite3
import tempfile
from contextlib import closing

import pytest

from tests.test_cve_shared_partition_migration import _alembic

_NEW_KEYS = {
    "debian-13",
    "rhel10-baseos",
    "rocky10-baseos",
    "alma10-baseos",
    "ol10-baseos",
    "centos-stream-9-baseos",
    "centos-stream-10-baseos",
    "fedora-42",
    "fedora-43",
    "leap-16.0",
    "freebsd-15",
}


def _keys(db_path):
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT version_key FROM shared_mirror_known_version"
        ).fetchall()
    return [r[0] for r in rows]


def test_the_current_releases_come_and_go_idempotently():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["--name", "shared", "upgrade", "head"], db_path)
        keys = _keys(db_path)
        assert _NEW_KEYS <= set(keys)
        _alembic(["--name", "shared", "stamp", "s21cveauto"], db_path)
        _alembic(["--name", "shared", "upgrade", "head"], db_path)
        assert len(_keys(db_path)) == len(keys)
        _alembic(["--name", "shared", "downgrade", "s21cveauto"], db_path)
        assert not _NEW_KEYS & set(_keys(db_path))
    finally:
        os.unlink(db_path)


def _pattern(version_key):
    import importlib.util  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    path = (
        Path(__file__).resolve().parents[1]
        / "alembic/shared/versions/s22mirrorcat_add_current_mirror_known_versions.py"
    )
    spec = importlib.util.spec_from_file_location("s22mirrorcat", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return next(r[4] for r in mod._ROWS if r[1] == version_key)


@pytest.mark.parametrize(
    "version_key,matches,not_matches",
    [
        ("rocky10-baseos", "Rocky 10.0", "AlmaLinux 10.0"),
        ("rhel10-baseos", "Red Hat Enterprise 10.0", "Rocky 10.0"),
        ("ol10-baseos", "Oracle Linux Server 10.0", "Oracle Linux Server 9.4"),
        ("alma10-baseos", "AlmaLinux 10.0", "AlmaLinux 9.5"),
        ("centos-stream-10-baseos", "CentOS Stream 10", "CentOS Stream 9"),
        ("debian-13", "Debian GNU/Linux 13", "Debian GNU/Linux 12"),
        ("fedora-42", "Fedora 42", "Fedora 43"),
        ("leap-16.0", "openSUSE Leap 16.0", "openSUSE Leap 15.6"),
        ("freebsd-15", "FreeBSD 15.0", "FreeBSD 14.2"),
    ],
)
def test_each_pattern_matches_its_own_release_only(version_key, matches, not_matches):
    rx = re.compile(_pattern(version_key), re.IGNORECASE)
    assert rx.search(matches)
    assert not rx.search(not_matches)
