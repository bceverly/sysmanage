# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q178qbodies: the View Queue Message Bodies role is seeded in the
Integration Management group and granted to admins, full holders and every
holder of Delete Queue Message (nobody loses the bodies they saw); a re-run
adds nothing; a downgrade removes it all; a tenant database is untouched."""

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
    / "q178qbodies_view_queue_message_bodies_role.py"
)
_ROLE = "View Queue Message Bodies"
_SCHEMA = (
    "CREATE TABLE user (id VARCHAR(36) PRIMARY KEY, is_admin BOOLEAN)",
    "CREATE TABLE security_roles (id VARCHAR(36) PRIMARY KEY, name VARCHAR(255),"
    " description VARCHAR(255), group_id VARCHAR(36))",
    "CREATE TABLE user_security_roles (id VARCHAR(36) PRIMARY KEY,"
    " user_id VARCHAR(36), role_id VARCHAR(36), granted_at DATETIME)",
)


def _migration():
    spec = importlib.util.spec_from_file_location("q178qbodies", _PATH)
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
        for role_id, name in (
            ("r1", "Edit Tags"),
            ("r2", "Delete Queue Message"),
        ):
            conn.execute(
                sa.text("INSERT INTO security_roles (id, name) VALUES (:i, :n)"),
                {"i": role_id, "n": name},
            )
        for user_id, admin in (
            ("admin", 1),
            ("full", 0),
            ("deleter", 0),
            ("tagger", 0),
            ("nobody", 0),
        ):
            conn.execute(
                sa.text("INSERT INTO user (id, is_admin) VALUES (:i, :a)"),
                {"i": user_id, "a": admin},
            )
        for grant_id, user_id, role_id in (
            ("g1", "full", "r1"),
            ("g2", "full", "r2"),
            ("g3", "deleter", "r2"),
            ("g4", "tagger", "r1"),
        ):
            conn.execute(
                sa.text(
                    "INSERT INTO user_security_roles (id, user_id, role_id)"
                    " VALUES (:g, :u, :r)"
                ),
                {"g": grant_id, "u": user_id, "r": role_id},
            )
    yield eng
    eng.dispose()


def _state(engine):
    with engine.connect() as conn:
        roles = conn.execute(
            sa.text("SELECT name, group_id FROM security_roles WHERE name = :n"),
            {"n": _ROLE},
        ).fetchall()
        holders = sorted(
            r[0]
            for r in conn.execute(
                sa.text(
                    "SELECT usr.user_id FROM user_security_roles usr JOIN "
                    "security_roles r ON r.id = usr.role_id WHERE r.name = :n"
                ),
                {"n": _ROLE},
            )
        )
    return roles, holders


def test_role_seeded_and_granted_to_delete_holders(engine):
    _run(engine, "upgrade")
    roles, holders = _state(engine)
    assert len(roles) == 1 and roles[0][1].endswith("000000000007")
    # each holder once: "full" is both a full holder and a delete holder
    assert holders == ["admin", "deleter", "full"]


def test_rerun_adds_no_role_and_no_grant(engine):
    _run(engine, "upgrade")
    first = _state(engine)
    _run(engine, "upgrade")
    assert _state(engine) == first


def test_delete_role_is_kept(engine):
    _run(engine, "upgrade")
    with engine.connect() as conn:
        kept = conn.execute(
            sa.text("SELECT COUNT(*) FROM user_security_roles WHERE role_id = 'r2'")
        ).scalar()
    assert kept == 2


def test_downgrade_removes_it_all(engine):
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    _run(engine, "downgrade")
    assert _state(engine) == ([], [])


def test_tenant_database_is_untouched():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    try:
        _run(eng, "upgrade")
        _run(eng, "downgrade")
        assert not sa.inspect(eng).get_table_names()
    finally:
        eng.dispose()


def test_chain_follows_the_previous_head():
    module = _migration()
    assert module.revision == "q178qbodies"
    assert module.down_revision == "q177malwarebudget"
