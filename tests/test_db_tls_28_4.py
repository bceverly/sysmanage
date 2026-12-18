# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A PostgreSQL server on another machine needs verified TLS (ROADMAP 28.4,
Bryan's decision of 2026-12-18); a local one is unchanged."""

import pytest

from backend.persistence import db_tls


@pytest.mark.parametrize(
    "host",
    ["localhost", "127.0.0.1", "::1", "[::1]", "0.0.0.0", "/var/run/postgresql",
     "", None, "localhost,127.0.0.1", "127.0.0.2"],
)  # fmt: skip
def test_local_hosts(host):
    assert db_tls.is_local_host(host)
    assert db_tls.libpq_tls_params(host, {}) == {}


@pytest.mark.parametrize("host", ["db.example.com", "10.0.0.5", "localhost,db2"])
def test_a_remote_host_gets_verify_full_against_the_system_cas(host):
    assert not db_tls.is_local_host(host)
    assert db_tls.libpq_tls_params(host, {}) == {
        "sslmode": "verify-full",
        "sslrootcert": "system",
    }


def test_verify_ca_and_a_private_ca_file_are_kept():
    params = db_tls.libpq_tls_params(
        "db.example.com", {"sslmode": "verify-ca", "sslrootcert": "/etc/ssl/pg-ca.pem"}
    )
    assert params == {"sslmode": "verify-ca", "sslrootcert": "/etc/ssl/pg-ca.pem"}


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer", "require"])
def test_a_mode_that_does_not_verify_is_refused_for_a_remote_host(mode):
    with pytest.raises(db_tls.DatabaseTlsError) as refused:
        db_tls.libpq_tls_params("db.example.com", {"sslmode": mode})
    assert "registry.sslmode" in str(refused.value)
    assert "verify-full" in str(refused.value)
    with pytest.raises(db_tls.DatabaseTlsError):
        db_tls.libpq_tls_params(
            "db.example.com", {"options": f"target_session_attrs=any&sslmode={mode}"}
        )


def test_options_win_and_are_not_repeated():
    config = {
        "options": "sslmode=verify-ca&sslrootcert=/x.pem",
        "sslmode": "verify-full",
    }
    assert db_tls.libpq_tls_params("db.example.com", config) == {}


def test_a_local_host_passes_an_explicit_setting_through():
    assert db_tls.libpq_tls_params("localhost", {"sslmode": "require"}) == {
        "sslmode": "require"
    }


def test_with_tls_appends_with_the_right_separator_and_quotes_paths():
    url = db_tls.with_tls(
        "postgresql://u:p@db.example.com:5432/sm", "db.example.com",
        {"sslrootcert": "/etc/ssl/my ca.pem"},
    )  # fmt: skip
    assert url.endswith("?sslmode=verify-full&sslrootcert=/etc/ssl/my%20ca.pem")
    url = db_tls.with_tls("postgresql://u:p@db/sm?x=1", "db", {})
    assert "?x=1&sslmode=verify-full&sslrootcert=system" in url
    assert db_tls.with_tls("postgresql://u:p@localhost/sm", "localhost", {}) == (
        "postgresql://u:p@localhost/sm"
    )


def _init_with(monkeypatch, database):
    from backend.persistence import db  # pylint: disable=import-outside-toplevel

    seen = {}
    monkeypatch.setattr(db, "PROD_ENGINE", None)
    monkeypatch.setattr(db, "PROD_SESSION_LOCAL", None)
    monkeypatch.setattr(db, "PROD_DATABASE_URL", None)
    monkeypatch.setattr(db.config, "get_config", lambda: {"database": database})
    monkeypatch.setattr(
        db, "_sized_engine", lambda url, _cfg: seen.setdefault("url", url)
    )
    db._init_production_database()  # pylint: disable=protected-access
    return seen["url"]


def test_the_server_connects_to_a_remote_database_with_verification(monkeypatch):
    base = {"user": "sm", "password": "pw", "port": 5432, "name": "sysmanage"}
    url = _init_with(monkeypatch, {**base, "host": "db.example.com"})
    assert "sslmode=verify-full" in url and "sslrootcert=system" in url
    local = _init_with(monkeypatch, {**base, "host": "localhost"})
    assert "sslmode" not in local


def test_the_server_refuses_a_remote_database_without_verification(monkeypatch):
    base = {"user": "sm", "password": "pw", "port": 5432, "name": "sysmanage"}
    with pytest.raises(db_tls.DatabaseTlsError):
        _init_with(
            monkeypatch, {**base, "host": "db.example.com", "sslmode": "require"}
        )
