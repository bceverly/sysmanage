# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q158rolekeychain: the Manage Alerting and Manage Provisioning roles are
seeded and granted to admins and full holders; live API keys without an
expiry get one a year out (flagged), revoked ones and ones with a date are
left alone; existing manual locks are marked as an administrator's; the
audit prune marker table appears; a re-run changes nothing; a downgrade
removes it all; a tenant database (no role tables) gets only what it holds."""

# pylint: disable=redefined-outer-name

import importlib.util
from datetime import datetime, timedelta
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
    / "q158rolekeychain_roles_key_lifetime_prune_marker.py"
)
_NEW = {"Manage Alerting", "Manage Provisioning"}
_SCHEMA = (
    "CREATE TABLE user (id VARCHAR(36) PRIMARY KEY, is_admin BOOLEAN,"
    " is_locked BOOLEAN NOT NULL DEFAULT 0, failed_login_attempts INTEGER)",
    "CREATE TABLE security_roles (id VARCHAR(36) PRIMARY KEY, name VARCHAR(255),"
    " description VARCHAR(255), group_id VARCHAR(36))",
    "CREATE TABLE user_security_roles (id VARCHAR(36) PRIMARY KEY,"
    " user_id VARCHAR(36), role_id VARCHAR(36), granted_at DATETIME)",
    "CREATE TABLE api_key (id VARCHAR(36) PRIMARY KEY, expires_at DATETIME,"
    " revoked_at DATETIME)",
    "CREATE TABLE audit_log (id VARCHAR(36) PRIMARY KEY)",
)
_OWN_DATE = datetime(2027, 3, 1)


def _migration():
    spec = importlib.util.spec_from_file_location("q158rolekeychain", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, step):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(_migration(), step)()


def _seed(conn):
    for role_id, name in (("r1", "Edit Tags"), ("r2", "Delete Host")):
        conn.execute(
            sa.text("INSERT INTO security_roles (id, name) VALUES (:i, :n)"),
            {"i": role_id, "n": name},
        )
    for user_id, admin, locked, failures in (
        ("admin", 1, 0, 0),
        ("full", 0, 0, 0),
        ("part", 0, 1, 0),
        ("guessed", 0, 1, 5),
    ):
        conn.execute(
            sa.text(
                "INSERT INTO user (id, is_admin, is_locked, failed_login_attempts)"
                " VALUES (:i, :a, :l, :f)"
            ),
            {"i": user_id, "a": admin, "l": locked, "f": failures},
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
    for key_id, expires, revoked in (
        ("open", None, None),
        ("dated", _OWN_DATE, None),
        ("gone", None, datetime(2026, 1, 1)),
    ):
        conn.execute(
            sa.text(
                "INSERT INTO api_key (id, expires_at, revoked_at) VALUES (:i, :e, :r)"
            ),
            {"i": key_id, "e": expires, "r": revoked},
        )


@pytest.fixture
def engine():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    with eng.begin() as conn:
        for ddl in _SCHEMA:
            conn.execute(sa.text(ddl))
        _seed(conn)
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


def _keys(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("SELECT id, expires_at, expiry_backfilled FROM api_key")
        ).fetchall()
    return {row[0]: (row[1], bool(row[2])) for row in rows}


def test_roles_seeded_in_their_groups_and_granted(engine):
    _run(engine, "upgrade")
    assert _NEW <= set(_roles(engine))
    assert _granted(engine) == {"admin": _NEW, "full": _NEW}
    with engine.connect() as conn:
        groups = dict(
            conn.execute(
                sa.text(
                    "SELECT name, group_id FROM security_roles WHERE name IN "
                    "('Manage Alerting', 'Manage Provisioning')"
                )
            ).fetchall()
        )
    assert groups["Manage Alerting"].endswith("000000000007")
    assert groups["Manage Provisioning"].endswith("000000000001")


def test_live_keys_without_expiry_get_a_year(engine):
    before = datetime.utcnow()
    _run(engine, "upgrade")
    keys = _keys(engine)
    expires, flagged = keys["open"]
    expires = datetime.fromisoformat(str(expires))
    assert flagged
    assert before + timedelta(days=364) < expires < before + timedelta(days=366)
    assert str(keys["dated"][0]).startswith("2027-03-01")
    assert keys["dated"][1] is False
    assert keys["gone"] == (None, False)


def test_only_manual_locks_become_admin_locks(engine):
    _run(engine, "upgrade")
    with engine.connect() as conn:
        rows = dict(
            conn.execute(sa.text("SELECT id, locked_by_admin FROM user")).fetchall()
        )
    assert bool(rows["part"]) is True  # locked with no failures counted
    assert bool(rows["guessed"]) is False  # a failed-sign-in lockout
    assert bool(rows["admin"]) is False


def test_marker_table_created(engine):
    _run(engine, "upgrade")
    columns = {c["name"] for c in sa.inspect(engine).get_columns("audit_chain_marker")}
    assert {"through_seq", "through_hash", "ranges", "signature", "chain_key"} <= (
        columns
    )


def test_rerun_changes_nothing(engine):
    _run(engine, "upgrade")
    first = (_keys(engine), sorted(_roles(engine)), _granted(engine))
    _run(engine, "upgrade")
    assert (_keys(engine), sorted(_roles(engine)), _granted(engine)) == first


def test_downgrade_removes_it_all(engine):
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    _run(engine, "downgrade")
    assert not _NEW & set(_roles(engine))
    assert not _granted(engine)
    inspector = sa.inspect(engine)
    assert "audit_chain_marker" not in inspector.get_table_names()
    assert "expiry_backfilled" not in {
        c["name"] for c in inspector.get_columns("api_key")
    }
    assert "locked_by_admin" not in {c["name"] for c in inspector.get_columns("user")}


def test_tenant_database_gets_only_the_marker_table():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    try:
        with eng.begin() as conn:
            conn.execute(sa.text("CREATE TABLE audit_log (id VARCHAR(36))"))
        _run(eng, "upgrade")
        assert set(sa.inspect(eng).get_table_names()) == {
            "audit_log",
            "audit_chain_marker",
        }
        _run(eng, "downgrade")
        assert sa.inspect(eng).get_table_names() == ["audit_log"]
    finally:
        eng.dispose()


def test_chain_follows_the_previous_head():
    module = _migration()
    assert module.revision == "q158rolekeychain"
    assert module.down_revision == "q157secretsatrest"
