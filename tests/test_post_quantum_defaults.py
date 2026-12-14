# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum on by default for NEW installations (28.18): decided once at
the first start, never for an installation that already has hosts or users
(migration q140pqdefaults), and never refusing classical key exchange where
this server's nginx cannot offer post-quantum."""

import json
import os
import sqlite3
import tempfile

import pytest

from backend.services import post_quantum
from tests.test_backup_rules_migration import _alembic


@pytest.fixture
def store(monkeypatch):
    """The settings bag, the host check, the channel flag and nginx, faked."""
    state = {"settings": {}, "hosts": False, "channel": [], "nginx": None,
             "fips": False, "override": False}  # fmt: skip
    monkeypatch.setattr(
        post_quantum.settings_service, "get_setting",
        lambda key, *a, **k: state["settings"].get(key),
    )  # fmt: skip
    monkeypatch.setattr(
        post_quantum.settings_service, "set_setting",
        lambda key, value: state["settings"].__setitem__(key, value) or True,
    )  # fmt: skip
    monkeypatch.setattr(post_quantum, "_existing_installation", lambda: state["hosts"])
    monkeypatch.setattr(post_quantum, "set_channel_required", state["channel"].append)
    monkeypatch.setattr(post_quantum, "server_nginx", lambda: state["nginx"])
    monkeypatch.setattr(post_quantum, "server_fips", lambda: state["fips"])
    monkeypatch.setattr(
        post_quantum, "fips_override_allowed", lambda: state["override"]
    )
    return state


CAPABLE = {"library": "OpenSSL 3.5.5", "capable": True}


def test_a_new_install_requires_both_where_nginx_can(store):
    store["nginx"] = CAPABLE
    assert post_quantum.apply_new_install_defaults() == "applied"
    assert store["channel"] == [True]
    assert store["settings"][post_quantum.SETTING] is True
    assert store["settings"][post_quantum.DEFAULTS_SETTING] == "applied"
    assert post_quantum.required() is True


@pytest.mark.parametrize(
    "nginx, fips, override",
    [
        (None, False, False),  # no nginx here: cannot tell
        ({"library": "OpenSSL 3.0.13", "capable": False}, False, False),
        (CAPABLE, True, False),  # FIPS mode without the override
    ],
)
def test_classical_stays_allowed_where_it_would_lock_agents_out(
    store, nginx, fips, override
):
    store.update(nginx=nginx, fips=fips, override=override)
    assert post_quantum.apply_new_install_defaults() == "applied"
    assert store["settings"][post_quantum.SETTING] is False
    assert store["channel"] == [True]  # the channel does not depend on nginx


def test_fips_with_the_override_refuses_classical(store):
    store.update(nginx=CAPABLE, fips=True, override=True)
    post_quantum.apply_new_install_defaults()
    assert store["settings"][post_quantum.SETTING] is True


def test_an_existing_install_keeps_what_it_had(store):
    store["settings"][post_quantum.DEFAULTS_SETTING] = "existing"
    store["nginx"] = CAPABLE
    assert post_quantum.apply_new_install_defaults() is None
    assert store["channel"] == []
    assert post_quantum.SETTING not in store["settings"]
    assert post_quantum.required() is post_quantum.DEFAULT_REQUIRED is False


def test_hosts_mark_an_install_upgraded_before_the_migration(store):
    store.update(hosts=True, nginx=CAPABLE)
    assert post_quantum.apply_new_install_defaults() == "existing"
    assert store["settings"] == {post_quantum.DEFAULTS_SETTING: "existing"}
    assert store["channel"] == []


def test_cannot_tell_decides_nothing_until_the_next_start(store):
    """2026-12-12, production: the tenant databases could not be read at
    startup (the multi-tenancy engine loads later), and an empty bootstrap
    database was taken for a new installation."""
    store.update(hosts=None, nginx=CAPABLE)
    assert post_quantum.apply_new_install_defaults() is None
    assert store["settings"] == {} and store["channel"] == []
    store["hosts"] = True  # the next start can tell
    assert post_quantum.apply_new_install_defaults() == "existing"
    assert store["channel"] == []


class _Session:
    def __init__(self, rows=(), fail=False):
        self.rows, self.fail = list(rows), fail

    def query(self, *_a):
        if self.fail:
            raise RuntimeError(
                "Per-tenant database routing requires the licensed engine"
            )
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False


def _installation(monkeypatch, bootstrap_rows=(), mt=True, registry=None):
    from backend.config import config  # pylint: disable=import-outside-toplevel
    from backend.persistence import (
        partitions,
    )  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(
        partitions, "_open_bootstrap_session", lambda: _Session(bootstrap_rows)
    )
    monkeypatch.setattr(config, "is_multitenancy_enabled", lambda: mt)
    monkeypatch.setattr(partitions, "partition_session", lambda **_k: registry)
    return post_quantum._existing_installation()  # pylint: disable=protected-access


def test_an_empty_bootstrap_with_tenants_is_an_existing_install(monkeypatch):
    assert _installation(monkeypatch, registry=_Session(["tenant-1"])) is True


def test_users_or_hosts_in_the_bootstrap_database_are_enough(monkeypatch):
    assert _installation(monkeypatch, bootstrap_rows=["row"], registry=None) is True


def test_a_truly_new_install(monkeypatch):
    assert _installation(monkeypatch, mt=False) is False
    assert _installation(monkeypatch, registry=_Session([])) is False


def test_an_unreadable_registry_is_unknown_not_new(monkeypatch):
    assert _installation(monkeypatch, registry=_Session(fail=True)) is None


def test_it_runs_once_and_an_admin_choice_stands(store):
    store["nginx"] = CAPABLE
    post_quantum.apply_new_install_defaults()
    store["settings"][post_quantum.SETTING] = False  # the admin allowed classical
    assert post_quantum.apply_new_install_defaults() is None
    assert store["settings"][post_quantum.SETTING] is False
    assert store["channel"] == [True]


def test_a_setting_chosen_before_the_first_start_is_kept(store):
    store["nginx"] = CAPABLE
    store["settings"][post_quantum.SETTING] = False
    post_quantum.apply_new_install_defaults()
    assert store["settings"][post_quantum.SETTING] is False


def test_reconcile_goes_on_when_the_defaults_fail(store, monkeypatch, tmp_path):
    def broken():
        raise RuntimeError("database not ready")

    flag = tmp_path / "post-quantum-required"
    monkeypatch.setattr(post_quantum, "apply_new_install_defaults", broken)
    monkeypatch.setattr(post_quantum, "flag_path", lambda: str(flag))
    store["settings"][post_quantum.SETTING] = True
    post_quantum.reconcile()
    assert flag.exists()


# Migration q140pqdefaults --------------------------------------------------


def _marker(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT settings FROM server_configuration").fetchall()
    finally:
        conn.close()
    for (raw,) in rows:
        settings = json.loads(raw) if isinstance(raw, str) else (raw or {})
        if settings and post_quantum.DEFAULTS_SETTING in settings:
            return settings
    return None


def _add_row(db_path, table):
    """A row in ``table`` with a value for every NOT NULL column."""
    conn = sqlite3.connect(db_path)
    try:
        columns = conn.execute(
            "SELECT * FROM pragma_table_info(?)", (table,)
        ).fetchall()
        names, values = [], []
        for _cid, name, kind, notnull, default, primary in columns:
            if not (notnull or primary) or default is not None:
                continue
            names.append(f'"{name}"')
            kind = (kind or "").upper()
            if "INT" in kind or "BOOL" in kind:
                values.append(0)
            elif "DATE" in kind or "TIME" in kind:
                values.append("2026-12-11 00:00:00")
            else:
                values.append(f"{table}-{name}")
        marks = ",".join("?" * len(values))
        # nosemgrep: sqlalchemy-execute-raw-query -- table and column names come from the schema the test created; the values are bound parameters
        conn.execute(
            f'INSERT INTO "{table}" ({",".join(names)}) VALUES ({marks})', values
        )
        conn.commit()
    finally:
        conn.close()


def test_the_migration_marks_only_installs_with_users_or_hosts():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert _marker(db_path) is None  # a new database: nothing decided
        _alembic(["downgrade", "q139verifyconcurrency"], db_path)
        _add_row(db_path, "user")
        _alembic(["upgrade", "head"], db_path)
        assert _marker(db_path) == {post_quantum.DEFAULTS_SETTING: "existing"}
        _alembic(["stamp", "q139verifyconcurrency"], db_path)
        _alembic(["upgrade", "head"], db_path)  # idempotent
        assert _marker(db_path) == {post_quantum.DEFAULTS_SETTING: "existing"}
        _alembic(["downgrade", "q139verifyconcurrency"], db_path)
        assert _marker(db_path) is None
    finally:
        os.unlink(db_path)


def test_the_migration_keeps_the_other_settings():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q139verifyconcurrency"], db_path)
        _add_row(db_path, "host")
        conn = sqlite3.connect(db_path)
        try:
            # An earlier migration made the singleton row already.
            assert (
                conn.execute("SELECT COUNT(*) FROM server_configuration").fetchone()[0]
                == 1
            )
            conn.execute(
                "UPDATE server_configuration SET settings = ?",
                (json.dumps({"jwt_minutes": 30}),),
            )
            conn.commit()
        finally:
            conn.close()
        _alembic(["upgrade", "head"], db_path)
        assert _marker(db_path) == {
            "jwt_minutes": 30,
            post_quantum.DEFAULTS_SETTING: "existing",
        }
    finally:
        os.unlink(db_path)
