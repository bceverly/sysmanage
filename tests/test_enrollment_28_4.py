# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Enrollment (ROADMAP 28.4): a host is its token, never its name (22.0).

``POST /host/register`` needs no login.  These tests drive the real handler
and prove what someone who knows a host's name -- with or without a valid
enrollment token or registration key -- can and cannot do:

* a registration naming an existing host gets neither its id nor its token,
  and (fixed 2026-12-18) no longer changes its addresses, active flag or
  advertised capabilities unless it proves it is that host's agent;
* an enrollment token for another tenant makes a NEW host there, with its
  own id and token;
* a registration key's use limit holds (the use is taken by one
  conditional UPDATE);
* refused credentials are rate limited per client address;
* a tenant admin cannot mint a provisioning token for another tenant.

The WebSocket half (SYSTEM_INFO naming another host, queued messages,
command results) is tests/test_inbound_identity_28_5.py.
"""

# pylint: disable=redefined-outer-name

import types
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import host_registration, provisioning_bundle
from backend.api.host import HostRegistration, register_host
from backend.config import config
from backend.persistence import models, partitions
from backend.persistence.db import Base
from backend.security import agent_identity, agent_mtls, enrollment_guard
from backend.security.roles import SecurityRoles
from backend.services import enrollment_service, host_tenant_index
from tests.test_agent_mtls import _csr

NONCE = "n" * 40
TOKEN = "sme_leaked_token"  # nosec B105  # a test value, not a secret
TENANT_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(host_registration.AuditService, "log", lambda **_kw: None)
    enrollment_guard.reset_for_tests()
    yield
    enrollment_guard.reset_for_tests()


def _session(engine):
    return sessionmaker(bind=engine)()


def _victim(engine, **extra):
    """An approved host with a credential, as an enrolled agent has it."""
    with _session(engine) as session:
        host = models.Host(
            fqdn="db1.example.com", active=True, approval_status="approved",
            ipv4="10.0.0.5", ipv6="fd00::5",
            host_token=models.generate_secure_host_token(), **extra,
        )  # fmt: skip
        session.add(host)
        session.commit()
        session.refresh(host)
        session.expunge(host)
        return host


def _reload(engine, host_id):
    with _session(engine) as session:
        return session.query(models.Host).filter(models.Host.id == host_id).one()


def _registration(**fields):
    base = {
        "active": False, "fqdn": "db1.example.com", "hostname": "db1",
        "ipv4": "203.0.113.66", "ipv6": "2001:db8::66",
        "agent_capabilities": {"persistent_host_token": True},
    }  # fmt: skip
    base.update(fields)
    return HostRegistration(**base)


def _request(address="198.51.100.7"):
    return types.SimpleNamespace(client=types.SimpleNamespace(host=address), headers={})


# --- a name is not an identity ----------------------------------------------


def test_a_registration_naming_a_host_gets_nothing_and_changes_nothing(engine):
    victim = _victim(engine)
    reply = register_host(_registration())
    assert "host_token" not in reply and "id" not in reply
    after = _reload(engine, victim.id)
    assert after.host_token == victim.host_token
    assert (after.ipv4, after.ipv6, after.active) == ("10.0.0.5", "fd00::5", True)
    with _session(engine) as session:
        assert session.query(models.Host).count() == 1


def test_the_hosts_own_nonce_proves_it(engine):
    victim = _victim(
        engine, registration_nonce_hash=agent_identity.registration_nonce_hash(NONCE)
    )
    reply = register_host(_registration(registration_nonce=NONCE, active=True))
    assert reply["id"] == str(victim.id)  # the lost-reply retry of 22.0
    assert _reload(engine, victim.id).ipv4 == "203.0.113.66"


def test_another_nonce_proves_nothing(engine):
    victim = _victim(
        engine, registration_nonce_hash=agent_identity.registration_nonce_hash(NONCE)
    )
    reply = register_host(_registration(registration_nonce="x" * 40))
    assert "host_token" not in reply
    assert _reload(engine, victim.id).ipv4 == "10.0.0.5"


def test_the_hosts_own_certificate_proves_it(engine):
    victim = _victim(engine)
    with _session(engine) as session:
        host = session.query(models.Host).filter(models.Host.id == victim.id).one()
        cert = agent_mtls.issue_from_csr(host, _csr())
        session.commit()
    header = quote(cert.public_bytes(serialization.Encoding.PEM).decode())
    reply = register_host(_registration(active=True), client_cert=header)
    assert "host_token" not in reply  # a certificate refreshes, it is no reissue
    assert _reload(engine, victim.id).ipv4 == "203.0.113.66"


def test_another_hosts_certificate_proves_nothing(engine):
    victim = _victim(engine)
    with _session(engine) as session:
        other = models.Host(fqdn="web9.example.com", active=True,
                            approval_status="approved")  # fmt: skip
        session.add(other)
        session.commit()
        cert = agent_mtls.issue_from_csr(other, _csr())
        session.commit()
    header = quote(cert.public_bytes(serialization.Encoding.PEM).decode())
    register_host(_registration(), client_cert=header)
    assert _reload(engine, victim.id).ipv4 == "10.0.0.5"


# --- a leaked enrollment token ------------------------------------------------


@pytest.fixture
def tenant_a(engine, monkeypatch):
    """Multi-tenancy on; TOKEN enrolls into tenant A, whose database is a
    second in-memory one.  The victim lives in the bootstrap database."""
    tenant_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=tenant_engine)
    monkeypatch.setattr(config, "is_multitenancy_enabled", lambda: True)
    monkeypatch.setattr(
        partitions, "resolve_engine",
        lambda partition=partitions.PARTITION_TENANT, tenant_id=None: (
            tenant_engine if tenant_id else engine
        ),
    )  # fmt: skip
    placement = {"tenant_id": TENANT_A, "site_id": None, "access_group_id": None}
    monkeypatch.setattr(
        enrollment_service, "resolve",
        lambda _s, token: placement if token == TOKEN else None,
    )  # fmt: skip
    monkeypatch.setattr(enrollment_service, "consume", lambda _s, t: t == TOKEN)
    monkeypatch.setattr(host_tenant_index, "bind_host_to_tenant", lambda *_a: True)
    yield tenant_engine
    tenant_engine.dispose()


def test_a_token_for_another_tenant_makes_a_new_host_there(engine, tenant_a):
    victim = _victim(engine)
    reply = register_host(_registration(enrollment_token=TOKEN))
    assert reply["id"] != str(victim.id)
    assert reply["host_token"] != victim.host_token
    assert _reload(engine, victim.id).ipv4 == "10.0.0.5"
    with _session(tenant_a) as session:
        newcomer = session.query(models.Host).one()
        assert newcomer.approval_status == "pending"  # a token never approves


def test_an_unknown_token_is_refused(engine, tenant_a):
    with pytest.raises(HTTPException) as refused:
        register_host(_registration(enrollment_token="sme_guess"), request=_request())
    assert refused.value.status_code == 403


# --- registration key use limit ---------------------------------------------


def _key(engine, **fields):
    # The database keeps the key's digest; the plaintext is the credential.
    from backend.security import secret_digest  # noqa: PLC0415

    raw = models.generate_registration_key()
    with _session(engine) as session:
        key = models.RegistrationKey(
            name="golden image", key=secret_digest.digest(raw), **fields
        )
        session.add(key)
        session.commit()
        return raw, key.id


def test_a_single_use_key_enrolls_one_host(engine):
    raw, key_id = _key(engine, max_uses=1)
    register_host(_registration(fqdn="new1.example.com", registration_key=raw))
    with pytest.raises(HTTPException) as refused:
        register_host(_registration(fqdn="new2.example.com", registration_key=raw))
    assert refused.value.status_code == 403
    with _session(engine) as session:
        key = session.query(models.RegistrationKey).filter_by(id=key_id).one()
        assert key.use_count == 1
        assert session.query(models.Host).count() == 1


@pytest.mark.parametrize(
    "fields",
    [{"revoked": True}, {"expires_at": datetime(2020, 1, 1)}],
)
def test_revoked_and_expired_keys_are_refused(engine, fields):
    raw, _key_id = _key(engine, **fields)
    with pytest.raises(HTTPException):
        register_host(_registration(fqdn="new1.example.com", registration_key=raw))
    with _session(engine) as session:
        assert session.query(models.Host).count() == 0


def test_an_unlimited_key_counts_its_uses(engine):
    raw, key_id = _key(
        engine, expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
        + timedelta(days=1),
    )  # fmt: skip
    for n in range(3):
        register_host(_registration(fqdn=f"new{n}.example.com", registration_key=raw))
    with _session(engine) as session:
        assert (
            session.query(models.RegistrationKey).filter_by(id=key_id).one().use_count
            == 3
        )


# --- the failed-credential rate limit ---------------------------------------


def test_refused_credentials_are_rate_limited_per_address(engine):
    request = _request("198.51.100.7")
    for _ in range(enrollment_guard.MAX_FAILURES):
        with pytest.raises(HTTPException) as refused:
            register_host(_registration(registration_key="guess"), request=request)
        assert refused.value.status_code == 403
    with pytest.raises(HTTPException) as limited:
        register_host(_registration(registration_key="guess"), request=request)
    assert limited.value.status_code == 429
    assert int(limited.value.headers["Retry-After"]) > 0
    # Another address is not affected, and neither is a registration that
    # carries no credential (a host that waits for approval).
    with pytest.raises(HTTPException) as other:
        register_host(
            _registration(registration_key="guess"), request=_request("192.0.2.1")
        )
    assert other.value.status_code == 403
    register_host(_registration(fqdn="plain.example.com"), request=request)


def test_the_window_passes():
    request = _request()
    for _ in range(enrollment_guard.MAX_FAILURES):
        enrollment_guard.record_failure(request, now=1000.0)
    with pytest.raises(HTTPException):
        enrollment_guard.check(request, True, now=1001.0)
    enrollment_guard.check(request, True, now=1000.0 + enrollment_guard.WINDOW_SECONDS)


def test_valid_enrollments_are_never_counted(engine, tenant_a):
    request = _request()
    for n in range(enrollment_guard.MAX_FAILURES + 5):
        register_host(
            _registration(fqdn=f"fleet{n}.example.com", enrollment_token=TOKEN),
            request=request,
        )


# --- provisioning tokens stay in the caller's tenant ------------------------


class _User:
    def __init__(self, *roles):
        self.roles = set(roles)

    def has_role(self, role):
        return role in self.roles


def test_a_tenant_admin_cannot_mint_for_another_tenant(monkeypatch):
    monkeypatch.setattr(provisioning_bundle, "get_active_tenant", lambda: TENANT_A)
    admin = _User(SecurityRoles.APPROVE_HOST_REGISTRATION)
    provisioning_bundle._check_tenant(TENANT_A, admin)  # its own: fine
    with pytest.raises(HTTPException) as refused:
        provisioning_bundle._check_tenant(str(uuid.uuid4()), admin)
    assert refused.value.status_code == 404
    monkeypatch.setattr(provisioning_bundle, "get_active_tenant", lambda: None)
    with pytest.raises(HTTPException):
        provisioning_bundle._check_tenant(TENANT_A, admin)


def test_the_operator_may_mint_for_any_tenant(monkeypatch):
    monkeypatch.setattr(provisioning_bundle, "get_active_tenant", lambda: None)
    provisioning_bundle._check_tenant(
        str(uuid.uuid4()), _User(SecurityRoles.MANAGE_TENANTS)
    )


def test_the_bundle_route_checks_the_tenant_before_minting(monkeypatch):
    minted = []
    monkeypatch.setattr(
        provisioning_bundle, "_require_provisioning_license", lambda: None
    )
    monkeypatch.setattr(config, "is_multitenancy_enabled", lambda: True)
    monkeypatch.setattr(provisioning_bundle, "get_active_tenant", lambda: TENANT_A)
    monkeypatch.setattr(
        provisioning_bundle.enrollment_service, "generate_token",
        lambda *a, **k: minted.append(a) or ("t", None),
    )  # fmt: skip
    body = provisioning_bundle.ProvisioningBundleRequest(
        tenant_id=str(uuid.uuid4()), server_host="sm.example.com"
    )
    with pytest.raises(HTTPException) as refused:
        provisioning_bundle.create_provisioning_bundle(
            body,
            current_user="ops",
            user=_User(SecurityRoles.APPROVE_HOST_REGISTRATION),
        )
    assert refused.value.status_code == 404 and not minted
