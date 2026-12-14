# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q144debianapt: every Debian (and Debian-based Kali) child-host row
installs the agent from the SysManage Debian APT repository instead of the
Ubuntu-only Launchpad PPA; an admin-edited row is left alone; idempotent and
reversible (SQLite)."""

import json
import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

_EXPECTED_ROWS = {
    ("kvm", "Debian", "11"),
    ("kvm", "Debian", "12"),
    ("lxd", "Debian", "12"),
    ("vmm", "Debian", "12"),
    ("wsl", "Debian", "12"),
    ("wsl", "Kali", "rolling"),
}


def _rows(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT child_type, distribution_name, distribution_version,"
            " agent_install_commands, agent_install_method"
            " FROM child_host_distribution"
            " WHERE distribution_name IN ('Debian', 'Kali')"
        ).fetchall()
    finally:
        conn.close()
    return {(r[0], r[1], r[2]): (r[3], r[4]) for r in rows}


def _set_commands(db_path, key, commands):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE child_host_distribution SET agent_install_commands = ?"
            " WHERE child_type = ? AND distribution_name = ?"
            " AND distribution_version = ?",
            (commands, *key),
        )
        conn.commit()
    finally:
        conn.close()


def _assert_debian_repo(cmds):
    joined = "\n".join(cmds)
    assert "ppa:" not in joined and "add-apt-repository" not in joined
    assert (
        "curl -fsSL https://repo.sysmanage.org/agent/sysmanage-archive-keyring.gpg"
        " -o /usr/share/keyrings/sysmanage-archive-keyring.gpg" in cmds
    )
    assert (
        'echo "deb [signed-by=/usr/share/keyrings/sysmanage-archive-keyring.gpg]'
        ' https://repo.sysmanage.org/agent/deb stable main"'
        " > /etc/apt/sources.list.d/sysmanage-agent.list" in cmds
    )
    # The keyring is fetched before the source that names it, and the
    # install comes last, after an update that sees the new source.
    assert cmds.index("apt-get install -y ca-certificates curl gnupg") < 3
    assert cmds[-2:] == ["apt-get update", "apt-get install -y sysmanage-agent"]
    # No single quotes (YAML / sh -c wrappers), no $VERSION placeholder.
    assert "'" not in joined and "$VERSION" not in joined


def test_debian_rows_use_the_debian_repository_and_it_reverses():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        rows = _rows(db_path)
        assert set(rows) == _EXPECTED_ROWS
        for cmds, method in rows.values():
            _assert_debian_repo(json.loads(cmds))
            assert method == "apt_sysmanage"

        _alembic(["stamp", "q143goneagent"], db_path)
        _alembic(["upgrade", "head"], db_path)  # re-run: same result
        assert _rows(db_path) == rows

        _alembic(["downgrade", "q143goneagent"], db_path)
        back = _rows(db_path)
        for key, (cmds, method) in back.items():
            assert "add-apt-repository -y ppa:bceverly/sysmanage-agent" in json.loads(
                cmds
            )
            assert method == ("apt_launchpad" if key[0] == "wsl" else "apt_obs")
        _alembic(["upgrade", "head"], db_path)
        assert _rows(db_path) == rows
    finally:
        os.unlink(db_path)


def test_an_admin_edited_row_is_left_alone():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q143goneagent"], db_path)
        custom = json.dumps(["apt-get install -y sysmanage-agent # from my mirror"])
        _set_commands(db_path, ("kvm", "Debian", "12"), custom)
        _alembic(["upgrade", "head"], db_path)
        rows = _rows(db_path)
        assert rows[("kvm", "Debian", "12")][0] == custom
        _assert_debian_repo(json.loads(rows[("lxd", "Debian", "12")][0]))
        _alembic(["downgrade", "q143goneagent"], db_path)
        assert _rows(db_path)[("kvm", "Debian", "12")][0] == custom
    finally:
        os.unlink(db_path)


def test_community_first_boot_recipe_for_debian_uses_the_repository():
    """With no Pro+ engine the first-boot snippets read these rows: the
    Debian recipe they hand out is the repository, not the PPA."""
    # pylint: disable=import-outside-toplevel
    from types import SimpleNamespace

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from backend.persistence import models
    from backend.services import first_boot_recipes as rec

    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        _alembic(["upgrade", "head"], db_path)
        session = sessionmaker(bind=engine)()
        try:
            loader = SimpleNamespace(get_module=lambda _code: None)
            recipes, source, _mirrors = rec.load_recipes(loader, session, models)
        finally:
            session.close()
        assert source == "database"
        _assert_debian_repo(recipes["debian"])
        assert any("ppa:bceverly" in c for c in recipes["ubuntu"])
    finally:
        engine.dispose()
        os.unlink(db_path)
