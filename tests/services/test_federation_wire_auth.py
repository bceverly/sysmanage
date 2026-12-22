# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Signed federation requests, version 2 (ROADMAP 28.4).

A site obeys only its own coordinator: every request is checked against the
certificate pinned for that peer, bound to method + path + time + nonce, and
a replay, a request signed by a different key, or a downgrade to the old
body-only signature is refused.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import time

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import config as config_module
from backend.persistence.models.federation_nonce import FederationRequestNonce
from backend.services import federation_identity_service as identity_svc
from backend.services import federation_wire_auth as wire
from tests.federation_crypto import (
    federation_signed_headers,
    make_rsa_identity,
    rsa_sign,
)

PATH = "/api/v1/federation/site/policies"
BODY = b'{"policy_id": "p", "version": 2}'


def _sign(key, message):
    return rsa_sign(key, message)


def signed_headers(key, *, method="POST", path=PATH, body=BODY, ts=None):
    """Both signatures for one request, made with ``key``."""
    return federation_signed_headers(key, method=method, path=path, body=body, ts=ts)


@pytest.fixture(scope="module")
def coordinator():
    return make_rsa_identity("coordinator")


@pytest.fixture(scope="module")
def other_coordinator():
    return make_rsa_identity("another-coordinator")


def _nonce_engine(url="sqlite:///:memory:"):
    """A database holding only the shared nonce table."""
    kwargs = {"connect_args": {"check_same_thread": False}}
    if url.endswith(":memory:"):
        kwargs["poolclass"] = StaticPool
    engine = sa.create_engine(url, **kwargs)
    FederationRequestNonce.__table__.create(engine, checkfirst=True)
    return engine


@pytest.fixture(autouse=True)
def nonce_db(monkeypatch):
    """Every test gets an empty shared nonce table (the request's engine)."""
    engine = _nonce_engine()
    monkeypatch.setattr(wire, "_default_nonce_bind", lambda: engine)
    yield engine
    engine.dispose()


def _legacy_policy(monkeypatch, accept):
    monkeypatch.setitem(
        config_module.config, "federation", {"accept_legacy_signatures": accept}
    )


def test_good_v2_request_verifies(coordinator):
    key, cert = coordinator
    headers = signed_headers(key)
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED


def test_another_coordinators_valid_signature_is_refused(
    coordinator, other_coordinator
):
    _key, pinned_cert = coordinator
    other_key = other_coordinator[0]
    headers = signed_headers(other_key)
    assert wire.verify_request(headers, "POST", PATH, BODY, pinned_cert) is None


def test_replayed_request_is_refused(coordinator):
    key, cert = coordinator
    headers = signed_headers(key)
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None


def test_stale_request_is_refused(coordinator):
    key, cert = coordinator
    old = int(time.time()) - wire.MAX_CLOCK_SKEW_SECONDS - 60
    headers = signed_headers(key, ts=old)
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None


def test_future_request_is_refused(coordinator):
    key, cert = coordinator
    ahead = int(time.time()) + wire.MAX_CLOCK_SKEW_SECONDS + 60
    headers = signed_headers(key, ts=ahead)
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None


def test_signature_is_bound_to_the_path(coordinator):
    key, cert = coordinator
    headers = signed_headers(key)
    other_path = "/api/v1/federation/site/commands"
    assert wire.verify_request(headers, "POST", other_path, BODY, cert) is None


def test_signature_is_bound_to_the_body(coordinator):
    key, cert = coordinator
    headers = signed_headers(key)
    tampered = b'{"policy_id": "p", "version": 1}'
    assert wire.verify_request(headers, "POST", PATH, tampered, cert) is None


def test_path_prefix_in_front_of_api_does_not_matter(coordinator):
    key, cert = coordinator
    headers = signed_headers(key, path="https://site.example/sysmanage" + PATH)
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED


def test_no_pinned_cert_is_refused(coordinator):
    key, _cert = coordinator
    assert wire.verify_request(signed_headers(key), "POST", PATH, BODY, None) is None


def test_legacy_only_request_accepted_while_allowed(coordinator, monkeypatch):
    _legacy_policy(monkeypatch, True)
    key, cert = coordinator
    headers = {wire.LEGACY_SIGNATURE_HEADER: _sign(key, BODY)}
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.LEGACY


def test_downgrade_to_legacy_refused_when_not_allowed(coordinator, monkeypatch):
    _legacy_policy(monkeypatch, False)
    key, cert = coordinator
    headers = {wire.LEGACY_SIGNATURE_HEADER: _sign(key, BODY)}
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None


def test_bad_v2_never_falls_back_to_a_good_legacy_signature(coordinator, monkeypatch):
    """Stripping nothing but corrupting v2 must not drop to the weaker check."""
    _legacy_policy(monkeypatch, True)
    key, cert = coordinator
    headers = signed_headers(key)
    headers[wire.SIGNATURE_HEADER] = _sign(key, b"something else")
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None


def test_unsigned_request_is_refused(coordinator):
    _key, cert = coordinator
    assert wire.verify_request({}, "POST", PATH, BODY, cert) is None


def test_headers_match_case_insensitively(coordinator):
    key, cert = coordinator
    headers = {k.lower(): v for k, v in signed_headers(key).items()}
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED


def test_sign_request_headers_round_trip(tmp_path, monkeypatch):
    """What the engines send verifies against this server's own cert."""
    monkeypatch.setattr(
        config_module,
        "get_federation_tls_cert_file",
        lambda: str(tmp_path / "identity-cert.pem"),
    )
    cert_path = identity_svc.ensure_federation_tls_cert()[0]
    with open(cert_path, encoding="utf-8") as fh:
        cert = fh.read()
    url = "https://coordinator.example" + PATH
    headers = wire.sign_request_headers("POST", url, BODY)
    assert set(headers) == {
        wire.LEGACY_SIGNATURE_HEADER,
        wire.SIGNATURE_HEADER,
        wire.TIMESTAMP_HEADER,
        wire.NONCE_HEADER,
    }
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED
    # Two requests with the same body still carry different nonces.
    again = wire.sign_request_headers("POST", url, BODY)
    assert again[wire.NONCE_HEADER] != headers[wire.NONCE_HEADER]
    assert wire.verify_request(again, "POST", PATH, BODY, cert) == wire.VERIFIED


class TestEnforcement:
    """Signatures are enforced on every real deployment (ROADMAP 28.4): the
    check used to follow api.certFile, which the nginx topology leaves unset,
    so production never checked a signature."""

    def test_production_behind_nginx_enforces(self, monkeypatch):
        monkeypatch.delenv("SYSMANAGE_DEV_MODE", raising=False)
        monkeypatch.setattr(config_module, "config", {"api": {"host": "127.0.0.1"}})
        assert config_module.federation_enforce_cert_pinning() is True

    def test_explicit_dev_box_relaxes(self, monkeypatch):
        monkeypatch.setenv("SYSMANAGE_DEV_MODE", "1")
        monkeypatch.setattr(config_module, "config", {"api": {"host": "127.0.0.1"}})
        assert config_module.federation_enforce_cert_pinning() is False

    def test_dev_mode_in_yaml_relaxes(self, monkeypatch):
        monkeypatch.delenv("SYSMANAGE_DEV_MODE", raising=False)
        monkeypatch.setattr(config_module, "config", {"api": {}, "dev_mode": True})
        assert config_module.federation_enforce_cert_pinning() is False

    def test_backend_tls_enforces_even_on_a_dev_box(self, monkeypatch):
        monkeypatch.setenv("SYSMANAGE_DEV_MODE", "1")
        monkeypatch.setattr(
            config_module,
            "config",
            {"api": {"certFile": "/c.pem", "keyFile": "/k.pem"}},
        )
        assert config_module.federation_enforce_cert_pinning() is True

    def test_operator_override_wins(self, monkeypatch):
        monkeypatch.delenv("SYSMANAGE_DEV_MODE", raising=False)
        monkeypatch.setattr(
            config_module,
            "config",
            {"api": {}, "federation": {"enforce_signatures": False}},
        )
        assert config_module.federation_enforce_cert_pinning() is False

    def test_legacy_signatures_refused_by_default(self, monkeypatch):
        """28.4 (Bryan, 2026-12-18): old-style signatures refused by default."""
        monkeypatch.setattr(config_module, "config", {"api": {}})
        assert config_module.federation_accept_legacy_signatures() is False

    def test_legacy_signatures_can_be_accepted_while_upgrading(self, monkeypatch):
        monkeypatch.setattr(
            config_module,
            "config",
            {"api": {}, "federation": {"accept_legacy_signatures": True}},
        )
        assert config_module.federation_accept_legacy_signatures() is True


def test_a_legacy_only_request_is_refused_by_default_and_told_the_fix(
    coordinator, monkeypatch
):
    monkeypatch.setitem(config_module.config, "federation", {})
    key, cert = coordinator
    headers = {wire.LEGACY_SIGNATURE_HEADER: _sign(key, BODY)}
    assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None
    detail = wire.refusal_detail(headers)
    assert "federation.accept_legacy_signatures: true" in detail
    assert "Upgrade the sending SysManage server" in detail


def test_refusal_detail_is_only_for_legacy_only_requests(coordinator, monkeypatch):
    monkeypatch.setitem(config_module.config, "federation", {})
    key, _cert = coordinator
    assert wire.refusal_detail(signed_headers(key)) is None
    assert wire.refusal_detail({}) is None
    _legacy_policy(monkeypatch, True)
    assert wire.refusal_detail({wire.LEGACY_SIGNATURE_HEADER: _sign(key, BODY)}) is None


class TestSharedReplayMemory:
    """Nonces live in the database (28.4): a replay is refused by another
    worker and after a restart, not only by the process that saw it."""

    def test_replay_to_another_worker_is_refused(self, coordinator, tmp_path):
        key, cert = coordinator
        url = f"sqlite:///{tmp_path / 'fed.db'}"
        worker_a, worker_b = _nonce_engine(url), _nonce_engine(url)
        try:
            session_a = sessionmaker(bind=worker_a)()
            session_b = sessionmaker(bind=worker_b)()
            headers = signed_headers(key)
            assert (
                wire.verify_request(headers, "POST", PATH, BODY, cert, db=session_a)
                == wire.VERIFIED
            )
            assert (
                wire.verify_request(headers, "POST", PATH, BODY, cert, db=session_b)
                is None
            )
            session_a.close()
            session_b.close()
        finally:
            worker_a.dispose()
            worker_b.dispose()

    def test_replay_after_a_restart_is_refused(self, coordinator, tmp_path):
        key, cert = coordinator
        url = f"sqlite:///{tmp_path / 'fed.db'}"
        headers = signed_headers(key)
        before = _nonce_engine(url)
        session = sessionmaker(bind=before)()
        assert (
            wire.verify_request(headers, "POST", PATH, BODY, cert, db=session)
            == wire.VERIFIED
        )
        session.close()
        before.dispose()
        after = _nonce_engine(url)
        session = sessionmaker(bind=after)()
        try:
            assert (
                wire.verify_request(headers, "POST", PATH, BODY, cert, db=session)
                is None
            )
        finally:
            session.close()
            after.dispose()

    def test_the_claim_survives_a_rolled_back_request(self, coordinator, nonce_db):
        """The nonce is committed on its own connection: a request that fails
        later (its session rolled back) cannot be replayed either."""
        key, cert = coordinator
        session = sessionmaker(bind=nonce_db)()
        headers = signed_headers(key)
        assert (
            wire.verify_request(headers, "POST", PATH, BODY, cert, db=session)
            == wire.VERIFIED
        )
        session.rollback()
        session.close()
        assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None

    def test_expired_nonces_are_pruned(self, coordinator, nonce_db):
        key, cert = coordinator
        table = FederationRequestNonce.__table__
        with nonce_db.begin() as conn:
            conn.execute(table.insert().values(nonce="old", expires_at=1))
        headers = signed_headers(key)
        assert wire.verify_request(headers, "POST", PATH, BODY, cert) == wire.VERIFIED
        with nonce_db.connect() as conn:
            rows = conn.execute(sa.select(table.c.nonce)).scalars().all()
        assert rows == [headers[wire.NONCE_HEADER]]

    def test_unrecordable_nonce_is_refused(self, coordinator, monkeypatch):
        """No nonce table (database not migrated): refuse, never accept."""
        bare = sa.create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        monkeypatch.setattr(wire, "_default_nonce_bind", lambda: bare)
        key, cert = coordinator
        try:
            assert (
                wire.verify_request(signed_headers(key), "POST", PATH, BODY, cert)
                is None
            )
        finally:
            bare.dispose()

    def test_a_connection_bound_session_records_on_its_engine(
        self, coordinator, nonce_db
    ):
        key, cert = coordinator
        with nonce_db.connect() as conn:
            session = sessionmaker(bind=conn)()
            headers = signed_headers(key)
            assert (
                wire.verify_request(headers, "POST", PATH, BODY, cert, db=session)
                == wire.VERIFIED
            )
            session.close()
        assert wire.verify_request(headers, "POST", PATH, BODY, cert) is None
