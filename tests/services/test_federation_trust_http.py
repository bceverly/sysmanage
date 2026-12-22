# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Federation trust boundaries over real HTTP, against the compiled engines
(ROADMAP 28.4).

* Coordinator side: a site authenticates with its own bearer AND its pinned
  signing certificate; it cannot name another site, cannot advance another
  site's commands, cannot take over another site's host-directory rows, and
  a replayed request is refused.
* Site side: only a push signed by the coordinator certificate this site
  pinned is accepted, a replay is refused, a policy never goes back to an
  older version, and a failed coordinator identity proof during enrollment
  leaves nothing pinned.

Skips when the engine ``.so`` is not built (OSS-only checkout).
"""

# pylint: disable=redefined-outer-name,import-outside-toplevel

import hashlib
import json
import logging
import uuid

import pytest
import sqlalchemy as sa
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.config import config as config_module
from backend.persistence import models
from backend.persistence.db import Base, get_db
from backend.services import federation_coordinator_service as coord_svc
from backend.services import federation_dispatch_service as dispatch_svc
from backend.services import federation_inbox_service as inbox_svc
from backend.services import federation_rollup_service as rollup_svc
from backend.services import federation_site_service as site_svc
from backend.services import federation_wire_auth as wire
from tests.federation_crypto import (
    federation_signed_headers,
    make_identity_keypair,
    make_rsa_identity,
    sign_enrollment_proof,
)

pytestmark = pytest.mark.integration


def _noop_gate(*_args, **_kwargs):
    def deco(func):
        return func

    return deco


def _stub_user():
    return {"id": "trust-test-user"}


@pytest.fixture(autouse=True)
def _signatures_enforced(monkeypatch):
    """Production posture: signatures enforced, legacy-only refused."""
    section = dict(config_module.config.get("federation") or {})
    section["enforce_signatures"] = True
    section["accept_legacy_signatures"] = False
    monkeypatch.setitem(config_module.config, "federation", section)
    # Nonces are recorded in the request's database (the engines pass their
    # session); anything without one lands in this throwaway table.
    nonce_engine = sa.create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(nonce_engine)
    monkeypatch.setattr(wire, "_default_nonce_bind", lambda: nonce_engine)
    yield
    nonce_engine.dispose()


def _memory_db():
    sa_engine = sa.create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(sa_engine)
    return sa_engine, sessionmaker(bind=sa_engine, expire_on_commit=False)


def _app(router, session_factory):
    def _test_get_db():
        sess = session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_db] = _test_get_db
    return TestClient(app)


def _router_kwargs(name):
    return {
        "db_dependency": Depends(get_db),
        "auth_dependency": Depends(_stub_user),
        "feature_gate": _noop_gate,
        "module_gate": _noop_gate,
        "models": models,
        "http_exception": HTTPException,
        "status_codes": status,
        "logger": logging.getLogger(name),
    }


def _signed_post(client, key, path, body, bearer, *, headers=None):
    raw = json.dumps(body).encode("utf-8")
    sent = headers or federation_signed_headers(key, method="POST", path=path, body=raw)
    return (
        client.post(
            path,
            content=raw,
            headers={
                "Authorization": f"Bearer {bearer}",
                "Content-Type": "application/json",
                **sent,
            },
        ),
        sent,
    )


# =============================================================================
# Coordinator (controller engine)
# =============================================================================


def _enroll_rsa_site(session, name):
    """Strict enrollment whose pinned site cert is an RSA signing cert."""
    identity_priv, identity_pub = make_identity_keypair()
    key, cert = make_rsa_identity(name)
    _site, token = site_svc.create_site(
        session,
        name=name,
        url=f"https://{name}.example",
        site_identity_public_key_pem=identity_pub,
    )
    proof = sign_enrollment_proof(identity_priv, role="site", tls_cert_pem=cert)
    site, bearer, _outbound = site_svc.complete_enrollment(
        session, plaintext_token=token, tls_cert_pem=cert, identity_proof_b64=proof
    )
    return site, bearer, key


@pytest.fixture(scope="module")
def controller_engine():
    from tests._engine_loader import require_engine

    return require_engine("federation_controller_engine")


@pytest.fixture
def coordinator(controller_engine):
    """Two enrolled sites.  Yields a namespace with the client, both sites'
    ids, bearers and signing keys, and the session factory."""
    from backend.api.proplus_routes import _cython_compat

    sa_engine, session_factory = _memory_db()
    with session_factory() as sess:
        site_a, bearer_a, key_a = _enroll_rsa_site(sess, "site-a")
        site_b, bearer_b, key_b = _enroll_rsa_site(sess, "site-b")
        sess.commit()
        ids = (str(site_a.id), str(site_b.id))
    with _cython_compat():
        router = controller_engine.get_federation_controller_router(
            **_router_kwargs("federation-trust-coordinator")
        )
    client = _app(router, session_factory)

    class _Ctx:  # pylint: disable=too-few-public-methods
        pass

    ctx = _Ctx()
    ctx.client = client
    ctx.site_a, ctx.site_b = ids
    ctx.bearer_a, ctx.bearer_b = bearer_a, bearer_b
    ctx.key_a, ctx.key_b = key_a, key_b
    ctx.sessions = session_factory
    try:
        yield ctx
    finally:
        sa_engine.dispose()


def test_site_signed_request_is_accepted(coordinator):
    path = f"/api/v1/federation/sites/{coordinator.site_a}/metadata"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {"host_count": 2},
        coordinator.bearer_a,
    )
    assert resp.status_code == 200, resp.text


def test_unsigned_site_request_is_refused(coordinator):
    path = f"/api/v1/federation/sites/{coordinator.site_a}/metadata"
    resp = coordinator.client.post(
        path,
        json={"host_count": 2},
        headers={"Authorization": f"Bearer {coordinator.bearer_a}"},
    )
    assert resp.status_code == 401


def test_site_a_bearer_naming_site_b_is_refused(coordinator):
    path = f"/api/v1/federation/sites/{coordinator.site_b}/metadata"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {"host_count": 999, "sysmanage_version": "pwned"},
        coordinator.bearer_a,
    )
    assert resp.status_code == 403
    with coordinator.sessions() as sess:
        site_b = site_svc.get_site(sess, coordinator.site_b)
        assert site_b.sysmanage_version is None
        assert site_b.host_count == 0


def test_bearer_with_another_sites_signature_is_refused(coordinator):
    """A leaked bearer is not enough: the request must be signed by the
    certificate pinned for THAT site."""
    path = f"/api/v1/federation/sites/{coordinator.site_a}/metadata"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_b,
        path,
        {"host_count": 2},
        coordinator.bearer_a,
    )
    assert resp.status_code == 401


def test_replayed_site_request_is_refused(coordinator):
    path = f"/api/v1/federation/sites/{coordinator.site_a}/metadata"
    body = {"host_count": 2}
    first, sent = _signed_post(
        coordinator.client, coordinator.key_a, path, body, coordinator.bearer_a
    )
    assert first.status_code == 200, first.text
    again, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        body,
        coordinator.bearer_a,
        headers=sent,
    )
    assert again.status_code == 401


def test_site_cannot_complete_another_sites_command(coordinator):
    with coordinator.sessions() as sess:
        cmd = dispatch_svc.dispatch_command(
            sess, command_type="reboot", target_site_id=coordinator.site_b
        )
        sess.commit()
        cmd_id = str(cmd.id)
    path = f"/api/v1/federation/sites/{coordinator.site_a}/command-results"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {
            "results": [
                {"command_id": cmd_id, "status": "failed", "result_summary": "x"}
            ]
        },
        coordinator.bearer_a,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["updated"] == 0
    assert resp.json()["skipped"] == [{"command_id": cmd_id, "reason": "not_found"}]
    with coordinator.sessions() as sess:
        row = dispatch_svc.get_command(sess, cmd_id)
        assert row.status == dispatch_svc.STATUS_QUEUED_AT_SITE


def test_site_cannot_take_over_another_sites_host(coordinator):
    host_id = uuid.uuid4()
    with coordinator.sessions() as sess:
        rollup_svc.upsert_host_directory_entry(
            sess, site_id=coordinator.site_b, host_id=host_id, fqdn="b1.example"
        )
        sess.commit()
    path = f"/api/v1/federation/sites/{coordinator.site_a}/host-directory"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {"entries": [{"host_id": str(host_id), "fqdn": "stolen.example"}]},
        coordinator.bearer_a,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["upserted"] == 0
    with coordinator.sessions() as sess:
        row = rollup_svc.get_host_directory_entry(sess, host_id)
        assert str(row.site_id) == coordinator.site_b
        assert row.fqdn == "b1.example"


def test_site_cannot_read_coordinator_views_with_its_bearer(coordinator):
    """The operator surface takes an operator login, not a site bearer: the
    test app's stub user stands in for that login, so here we only check the
    ingest routes never answer with another site's data."""
    path = f"/api/v1/federation/sites/{coordinator.site_a}/rollups/hosts"
    resp, _ = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {"host_count": 1, "active_count": 1},
        coordinator.bearer_a,
    )
    assert resp.status_code == 200, resp.text
    assert set(resp.json()) == {"licensed", "snapshot_at"}


# =============================================================================
# Site (site engine)
# =============================================================================

_INBOUND_TOKEN = "trust-test-coordinator-bearer"


@pytest.fixture(scope="module")
def site_engine():
    from tests._engine_loader import require_engine

    return require_engine("federation_site_engine")


@pytest.fixture(scope="module")
def coordinator_keys():
    """(pinned coordinator key, its cert), plus a second coordinator's key."""
    key, cert = make_rsa_identity("coordinator")
    other_key = make_rsa_identity("another-coordinator")[0]
    return key, cert, other_key


@pytest.fixture
def site(site_engine, coordinator_keys):
    from backend.api.proplus_routes import _cython_compat

    _key, cert, _other = coordinator_keys
    sa_engine, session_factory = _memory_db()
    with session_factory() as sess:
        coord_svc.start_enrollment(
            sess, coordinator_url="https://coord.example", coordinator_tls_cert_pem=cert
        )
        coord_svc.mark_enrolled(
            sess,
            site_id=str(uuid.uuid4()),
            site_tls_cert_pem="site-cert",
            coordinator_inbound_bearer_token_hash=hashlib.sha256(
                _INBOUND_TOKEN.encode("utf-8")
            ).hexdigest(),
        )
        sess.commit()
    with _cython_compat():
        router = site_engine.get_federation_site_router(
            **_router_kwargs("federation-trust-site")
        )
    client = _app(router, session_factory)
    try:
        yield client, session_factory
    finally:
        sa_engine.dispose()


_POLICY_PATH = "/api/v1/federation/site/policies"


def _policy(policy_id, version, channel):
    return {
        "policy_id": policy_id,
        "policy_type": "update_profile",
        "name": "default",
        "definition": {"channel": channel},
        "version": version,
    }


def test_policy_signed_by_own_coordinator_is_accepted(site, coordinator_keys):
    client, _sessions = site
    key, _cert, _other = coordinator_keys
    resp, _ = _signed_post(
        client,
        key,
        _POLICY_PATH,
        _policy(str(uuid.uuid4()), 1, "stable"),
        _INBOUND_TOKEN,
    )
    assert resp.status_code == 200, resp.text


def test_policy_signed_by_another_coordinator_is_refused(site, coordinator_keys):
    client, sessions = site
    _key, _cert, other_key = coordinator_keys
    policy_id = str(uuid.uuid4())
    resp, _ = _signed_post(
        client, other_key, _POLICY_PATH, _policy(policy_id, 1, "evil"), _INBOUND_TOKEN
    )
    assert resp.status_code == 401
    with sessions() as sess:
        with pytest.raises(inbox_svc.ReceivedPolicyNotFoundError):
            inbox_svc.get_received_policy(sess, policy_id)


def test_replayed_policy_push_is_refused(site, coordinator_keys):
    client, _sessions = site
    key, _cert, _other = coordinator_keys
    body = _policy(str(uuid.uuid4()), 1, "stable")
    first, sent = _signed_post(client, key, _POLICY_PATH, body, _INBOUND_TOKEN)
    assert first.status_code == 200, first.text
    again, _ = _signed_post(
        client, key, _POLICY_PATH, body, _INBOUND_TOKEN, headers=sent
    )
    assert again.status_code == 401


def test_policy_signature_does_not_authorize_a_command(site, coordinator_keys):
    """The signature is bound to the route: a policy push's headers cannot
    carry a command."""
    client, _sessions = site
    key, _cert, _other = coordinator_keys
    command = {
        "command_id": str(uuid.uuid4()),
        "command_type": "reboot",
        "parameters": {},
        "target_host_ids": [],
    }
    raw = json.dumps(command).encode("utf-8")
    headers = federation_signed_headers(key, method="POST", path=_POLICY_PATH, body=raw)
    resp, _ = _signed_post(
        client,
        key,
        "/api/v1/federation/site/commands",
        command,
        _INBOUND_TOKEN,
        headers=headers,
    )
    assert resp.status_code == 401


def test_older_policy_version_is_not_applied(site, coordinator_keys):
    client, sessions = site
    key, _cert, _other = coordinator_keys
    policy_id = str(uuid.uuid4())
    for version, channel in ((3, "stable"), (1, "old")):
        resp, _ = _signed_post(
            client,
            key,
            _POLICY_PATH,
            _policy(policy_id, version, channel),
            _INBOUND_TOKEN,
        )
        assert resp.status_code == 200, resp.text
    with sessions() as sess:
        row = inbox_svc.get_received_policy(sess, policy_id)
        assert row.version == 3
        assert json.loads(row.definition_json) == {"channel": "stable"}


def test_failed_identity_proof_pins_nothing(site_engine, coordinator_keys):
    """A pending site whose coordinator proof does not verify keeps nothing
    the wizard fetched: the old engine committed the cert first."""
    from backend.api.proplus_routes import _cython_compat

    _key, cert, _other = coordinator_keys
    _priv, identity_pub = make_identity_keypair()
    rogue_cert = make_rsa_identity("rogue")[1]
    sa_engine, session_factory = _memory_db()
    try:
        with session_factory() as sess:
            coord_svc.start_enrollment(
                sess,
                coordinator_url="https://coord.example",
                coordinator_tls_cert_pem=cert,
                coordinator_identity_public_key_pem=identity_pub,
            )
            sess.commit()
        with _cython_compat():
            router = site_engine.get_federation_site_router(
                **_router_kwargs("federation-trust-enroll")
            )
        client = _app(router, session_factory)
        resp = client.post(
            "/api/v1/federation/site/enroll",
            json={
                "coordinator_url": "https://coord.example",
                "enrollment_token": "token",
                "coordinator_tls_cert_pem": rogue_cert,
                "coordinator_identity_proof": "bm90IGEgcHJvb2Y=",
                "site_tls_cert_pem": "site-cert",
            },
        )
        assert resp.status_code == 401, resp.text
        with session_factory() as sess:
            row = coord_svc.get_coordinator(sess)
            assert row.coordinator_tls_cert_pem == cert
            assert row.coordinator_identity_public_key_pem == identity_pub
    finally:
        sa_engine.dispose()


def _site_worker(site_engine, sa_engine):
    """One "uvicorn worker": its own engine router over a shared database."""
    from backend.api.proplus_routes import _cython_compat

    factory = sessionmaker(bind=sa_engine, expire_on_commit=False)
    with _cython_compat():
        router = site_engine.get_federation_site_router(
            **_router_kwargs("federation-trust-worker")
        )
    return _app(router, factory), factory


def test_replay_to_another_worker_or_after_a_restart_is_refused(
    site_engine, coordinator_keys, tmp_path
):
    """28.4: nonces are kept in the request's database, not process memory,
    so a captured push replayed to a second worker, or to the restarted
    server, is refused (it used to be accepted there)."""
    key, cert, _other = coordinator_keys
    url = f"sqlite:///{tmp_path / 'site.db'}"
    first_engine = sa.create_engine(url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(first_engine)
    with sessionmaker(bind=first_engine)() as sess:
        coord_svc.start_enrollment(
            sess, coordinator_url="https://coord.example", coordinator_tls_cert_pem=cert
        )
        coord_svc.mark_enrolled(
            sess,
            site_id=str(uuid.uuid4()),
            site_tls_cert_pem="site-cert",
            coordinator_inbound_bearer_token_hash=hashlib.sha256(
                _INBOUND_TOKEN.encode("utf-8")
            ).hexdigest(),
        )
        sess.commit()
    second_engine = sa.create_engine(url, connect_args={"check_same_thread": False})
    try:
        worker_a, factory = _site_worker(site_engine, first_engine)
        worker_b, _ = _site_worker(site_engine, second_engine)
        body = _policy(str(uuid.uuid4()), 1, "stable")
        first, sent = _signed_post(worker_a, key, _POLICY_PATH, body, _INBOUND_TOKEN)
        assert first.status_code == 200, first.text
        # The nonce is in the request's own database.
        with factory() as sess:
            stored = sess.query(models.FederationRequestNonce.nonce).all()
        assert [row[0] for row in stored] == [sent["X-Federation-Nonce"]]
        again, _ = _signed_post(
            worker_b, key, _POLICY_PATH, body, _INBOUND_TOKEN, headers=sent
        )
        assert again.status_code == 401
        first_engine.dispose()
        second_engine.dispose()
        restarted = sa.create_engine(url, connect_args={"check_same_thread": False})
        try:
            worker_c, _ = _site_worker(site_engine, restarted)
            after, _ = _signed_post(
                worker_c, key, _POLICY_PATH, body, _INBOUND_TOKEN, headers=sent
            )
            assert after.status_code == 401
        finally:
            restarted.dispose()
    finally:
        first_engine.dispose()
        second_engine.dispose()


def test_coordinator_records_site_nonces_in_its_database(coordinator):
    path = f"/api/v1/federation/sites/{coordinator.site_a}/metadata"
    resp, sent = _signed_post(
        coordinator.client,
        coordinator.key_a,
        path,
        {"host_count": 2},
        coordinator.bearer_a,
    )
    assert resp.status_code == 200, resp.text
    with coordinator.sessions() as sess:
        stored = sess.query(models.FederationRequestNonce.nonce).all()
    assert [row[0] for row in stored] == [sent["X-Federation-Nonce"]]
