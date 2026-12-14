# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q141obsdpkgname: the OpenBSD VMM child-host install commands fetch the
agent package under the name it declares (``sysmanage-agent-<v>p0.tgz``, per
release), since pkg_add refuses the flat ``-openbsd80.tgz`` name; idempotent
and reversible (SQLite)."""

import json
import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic


def _commands(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT distribution_version, agent_install_commands"
            " FROM child_host_distribution"
            " WHERE child_type = 'vmm' AND distribution_name = 'OpenBSD'"
            " AND distribution_version IN ('7.9', '8.0')"
        ).fetchall()
    finally:
        conn.close()
    return {version: json.loads(cmds) for version, cmds in rows}


def test_commands_use_the_declared_package_name_and_it_reverses():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        rows = _commands(db_path)
        assert set(rows) == {"7.9", "8.0"}
        for version, cmds in rows.items():
            install = cmds[0]
            assert "F=sysmanage-agent-${V}p0.tgz;" in install
            assert f"/agent/openbsd/packages/$V/{version};" in install
            assert "/agent/openbsd/latest.txt" in install
            assert install.index("sha256 -q") < install.index(
                "pkg_add -D unsigned ./$F"
            )
            assert (
                "-openbsd" not in install and "/tmp/sysmanage-agent.tgz" not in install
            )
            # cloud-init single-quotes entries; callers replace $VERSION.
            assert "'" not in install and "$VERSION" not in install
            assert cmds[1:] == [
                "rcctl enable sysmanage_agent",
                "rcctl start sysmanage_agent",
            ]
        _alembic(["stamp", "q140pqdefaults"], db_path)
        _alembic(["upgrade", "head"], db_path)  # re-run: same result
        assert _commands(db_path) == rows
        _alembic(["downgrade", "q140pqdefaults"], db_path)
        back = _commands(db_path)
        assert any("openbsd79.tgz" in c for c in back["7.9"])
        assert any("openbsd80.tgz" in c for c in back["8.0"])
        _alembic(["upgrade", "head"], db_path)
        assert _commands(db_path) == rows
    finally:
        os.unlink(db_path)
