# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q154sharedroles: the seven shared-state roles are seeded, granted to admins
and to operators who already hold every other role (so nobody who used those
pages loses them on upgrade), a re-run changes nothing, a downgrade removes
them, a tenant database (no role tables) is left alone, and Manage Server
Settings lands in the Settings group found by name."""

# pylint: disable=redefined-outer-name

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from alembic.migration import MigrationContext
from alembic.operations import Operations

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "q154sharedroles_add_shared_state_roles.py"
)
_NEW = {
    "Send Broadcast",
    "Manage Agent Configuration",
    "Manage Server Settings",
    "Manage Repository Mirrors",
    "Manage Package Profiles",
    "Manage Report Templates",
    "Manage Dynamic Secrets",
}
_SCHEMA = (
    "CREATE TABLE user (id VARCHAR(36) PRIMARY KEY, is_admin BOOLEAN)",
    "CREATE TABLE security_roles (id VARCHAR(36) PRIMARY KEY, name VARCHAR(255),"
    " description VARCHAR(255), group_id VARCHAR(36))",
    "CREATE TABLE user_security_roles (id VARCHAR(36) PRIMARY KEY,"
    " user_id VARCHAR(36), role_id VARCHAR(36), granted_at DATETIME)",
)


def _migration():
    spec = importlib.util.spec_from_file_location("q154sharedroles", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, step):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(_migration(), step)()


@pytest.fixture
def engine():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    with eng.begin() as conn:
        for ddl in _SCHEMA:
            conn.execute(sa.text(ddl))
        for role_id, name in (("r1", "Edit Tags"), ("r2", "Delete Host")):
            conn.execute(
                sa.text("INSERT INTO security_roles (id, name) VALUES (:i, :n)"),
                {"i": role_id, "n": name},
            )
        for user_id, admin in (("admin", 1), ("full", 0), ("part", 0)):
            conn.execute(
                sa.text("INSERT INTO user (id, is_admin) VALUES (:i, :a)"),
                {"i": user_id, "a": admin},
            )
        for grant_id, user_id, role_id in (
            ("g1", "full", "r1"),
            ("g2", "full", "r2"),
            ("g3", "part", "r1"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO user_security_roles (id, user_id, role_id) "
                    "VALUES (:g, :u, :r)"
                ),
                {"g": grant_id, "u": user_id, "r": role_id},
            )
    yield eng
    eng.dispose()


def _granted(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "SELECT usr.user_id, r.name FROM user_security_roles usr "
                "JOIN security_roles r ON r.id = usr.role_id"
            )
        ).fetchall()
    found = {}
    for user_id, name in rows:
        if name in _NEW:
            found.setdefault(user_id, set()).add(name)
    return found


def _roles(engine):
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(sa.text("SELECT name FROM security_roles"))]


def test_roles_seeded_and_granted_to_admins_and_full_holders(engine):
    _run(engine, "upgrade")
    assert _NEW <= set(_roles(engine))
    assert _granted(engine) == {"admin": _NEW, "full": _NEW}


def test_rerun_changes_nothing(engine):
    _run(engine, "upgrade")
    with engine.connect() as conn:
        before = conn.execute(
            sa.text("SELECT COUNT(*) FROM user_security_roles")
        ).scalar()
    _run(engine, "upgrade")
    with engine.connect() as conn:
        after = conn.execute(
            sa.text("SELECT COUNT(*) FROM user_security_roles")
        ).scalar()
    assert after == before
    assert sorted(_roles(engine)).count("Manage Server Settings") == 1


def test_downgrade_removes_roles_and_grants(engine):
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    _run(engine, "downgrade")
    assert not _NEW & set(_roles(engine))
    assert not _granted(engine)


def test_tenant_database_left_alone():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    try:
        _run(eng, "upgrade")
        _run(eng, "downgrade")
        assert sa.inspect(eng).get_table_names() == []
    finally:
        eng.dispose()


def test_chain_follows_the_previous_head():
    module = _migration()
    assert module.revision == "q154sharedroles"
    assert module.down_revision == "q153clmroles"


def _group_of(engine, name):
    with engine.connect() as conn:
        return conn.execute(
            sa.text("SELECT group_id FROM security_roles WHERE name = :n"), {"n": name}
        ).scalar()


def test_server_settings_role_in_the_settings_group_by_name(engine):
    # ...0010 is "Settings" or "Host Account Management" depending on which
    # old migration ran first, so the group is found by its name.
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE security_role_groups (id VARCHAR(36) PRIMARY KEY,"
                " name VARCHAR(255), description VARCHAR(255))"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO security_role_groups (id, name) VALUES "
                "('00000000-0000-0000-0000-000000000010', 'Host Account Management'),"
                "('00000000-0000-0000-0000-000000000011', 'Settings')"
            )
        )
    _run(engine, "upgrade")
    assert _group_of(engine, "Manage Server Settings") == (
        "00000000-0000-0000-0000-000000000011"
    )
    assert _group_of(engine, "Send Broadcast") == (
        "00000000-0000-0000-0000-000000000001"
    )


def test_server_settings_role_falls_back_to_security_group(engine):
    _run(engine, "upgrade")
    assert _group_of(engine, "Manage Server Settings") == (
        "00000000-0000-0000-0000-000000000009"
    )
