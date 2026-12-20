# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Agent mutual TLS on by default for NEW installations (ROADMAP 28.4).

A new installation enforces agent certificates from its first start; an
existing one keeps its mode (and is shown the recommendation); and the
default can never lock hosts out before nginx is passing certificates on.
"""

import types
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import HTTPException

from backend.api import agent_mtls_settings, agent_poll
from backend.security import agent_mtls, agent_mtls_defaults
from backend.services import post_quantum


@pytest.fixture
def store(monkeypatch):
    """The settings bag and the "existing installation" test, faked."""
    state = {"settings": {}, "existing": False}
    from backend.config import settings_service

    monkeypatch.setattr(
        settings_service, "get_setting",
        lambda key, *a, **k: state["settings"].get(key),
    )  # fmt: skip
    monkeypatch.setattr(
        settings_service, "set_setting",
        lambda key, value: state["settings"].__setitem__(key, value) or True,
    )  # fmt: skip
    monkeypatch.setattr(
        post_quantum, "_existing_installation", lambda: state["existing"]
    )
    agent_mtls_defaults.reset_for_tests()
    yield state
    agent_mtls_defaults.reset_for_tests()


# --- the once-only decision -------------------------------------------------


def test_a_new_installation_enforces(store):
    assert agent_mtls_defaults.apply_new_install_defaults() == "applied"
    assert store["settings"][agent_mtls.MODE_SETTING] == agent_mtls.MODE_ENFORCED
    assert agent_mtls.mode_for_host(None) == agent_mtls.MODE_ENFORCED
    assert agent_mtls_defaults.installation_default() == "applied"


def test_an_existing_installation_keeps_its_mode(store):
    store["existing"] = True
    assert agent_mtls_defaults.apply_new_install_defaults() == "existing"
    assert agent_mtls.MODE_SETTING not in store["settings"]
    # Unset means the 25.10 default: optional, so no running fleet is cut off.
    assert agent_mtls.mode_for_host(None) == agent_mtls.MODE_OPTIONAL


def test_an_existing_admin_choice_is_kept(store):
    store["existing"] = True
    store["settings"][agent_mtls.MODE_SETTING] = agent_mtls.MODE_OFF
    agent_mtls_defaults.apply_new_install_defaults()
    assert store["settings"][agent_mtls.MODE_SETTING] == agent_mtls.MODE_OFF


def test_it_is_decided_once(store):
    agent_mtls_defaults.apply_new_install_defaults()
    store["settings"][agent_mtls.MODE_SETTING] = agent_mtls.MODE_OPTIONAL
    assert agent_mtls_defaults.apply_new_install_defaults() is None
    assert store["settings"][agent_mtls.MODE_SETTING] == agent_mtls.MODE_OPTIONAL


def test_an_unreadable_database_decides_nothing(store):
    store["existing"] = None
    assert agent_mtls_defaults.apply_new_install_defaults() is None
    assert store["settings"] == {}


def test_reconcile_is_never_fatal(store, monkeypatch):
    def broken():
        raise RuntimeError("database down")

    monkeypatch.setattr(agent_mtls_defaults, "apply_new_install_defaults", broken)
    agent_mtls_defaults.reconcile()  # no raise


# --- new tenants (Bryan 2026-12-20) -----------------------------------------


def test_a_new_tenant_enforces_once_nginx_passes_certificates_on(store):
    store["existing"] = True  # also on an installation made before 28.4
    agent_mtls_defaults.note_certificate_seen()
    assert agent_mtls_defaults.new_tenant_settings() == {
        agent_mtls.MODE_SETTING: agent_mtls.MODE_ENFORCED
    }


def test_a_new_tenant_keeps_the_server_mode_until_nginx_is_proven(store):
    # Enforcing before nginx passes certificates on would refuse every host.
    assert agent_mtls_defaults.new_tenant_settings() == {}


def test_new_tenant_settings_are_never_fatal(store, monkeypatch):
    def broken():
        raise RuntimeError("registry down")

    monkeypatch.setattr(agent_mtls_defaults, "certificate_seen", broken)
    assert agent_mtls_defaults.new_tenant_settings() == {}


# --- no lockout before nginx passes certificates on -------------------------


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=2)


def _host():
    return types.SimpleNamespace(
        id=uuid.uuid4(), fqdn="web1.example.com", approval_status="approved",
        certificate_serial=None, previous_certificate_serial=None,
        certificate_issued_at=None, certificate_expires_at=None,
        certificate_last_presented_at=None, client_certificate=None,
    )  # fmt: skip


def _csr():
    key = ec.generate_private_key(ec.SECP384R1())
    return (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )


def _issued(host):
    return agent_mtls.issue_from_csr(host, _csr(), now=_now())


def _header(cert):
    return quote(cert.public_bytes(serialization.Encoding.PEM).decode())


def _request(header=None):
    headers = {agent_mtls.CLIENT_CERT_HEADER: header} if header else {}
    return types.SimpleNamespace(headers=headers)


class _Db:
    def commit(self):
        """Nothing to commit."""


@pytest.fixture
def new_install(store):
    agent_mtls_defaults.apply_new_install_defaults()
    return store


def test_default_enforcement_waits_for_nginx(new_install):
    """A host holding a certificate that nginx never asked for is not cut off
    by the DEFAULT enforcement before any certificate has arrived."""
    host = _host()
    _issued(host)
    agent_poll._check_certificate(_Db(), host, _request(), False)  # no raise


def test_a_wrong_certificate_is_refused_even_before_nginx_is_proven(new_install):
    owner, other = _host(), _host()
    cert = _issued(owner)
    _issued(other)
    with pytest.raises(HTTPException) as refused:
        agent_poll._check_certificate(_Db(), other, _request(_header(cert)), False)
    assert refused.value.detail["code"] == agent_mtls.CERT_INVALID


def test_the_first_certificate_makes_enforcement_real(new_install):
    host, other = _host(), _host()
    cert = _issued(host)
    _issued(other)
    agent_poll._check_certificate(_Db(), host, _request(_header(cert)), False)
    assert agent_mtls_defaults.SEEN_SETTING in new_install["settings"]
    with pytest.raises(HTTPException) as refused:
        agent_poll._check_certificate(_Db(), other, _request(), False)
    assert refused.value.detail["code"] == agent_mtls.CERT_REQUIRED


def test_the_latch_survives_a_restart(new_install):
    new_install["settings"][agent_mtls_defaults.SEEN_SETTING] = "2026-12-18T00:00:00"
    agent_mtls_defaults.reset_for_tests()  # a new process
    host = _host()
    _issued(host)
    with pytest.raises(HTTPException):
        agent_poll._check_certificate(_Db(), host, _request(), False)


def test_an_admin_chosen_enforcement_is_never_relaxed(store):
    """An existing installation whose admin enforced: no relaxation, even
    though this process has not seen a certificate yet."""
    store["existing"] = True
    agent_mtls_defaults.apply_new_install_defaults()
    store["settings"][agent_mtls.MODE_SETTING] = agent_mtls.MODE_ENFORCED
    host = _host()
    _issued(host)
    with pytest.raises(HTTPException) as refused:
        agent_poll._check_certificate(_Db(), host, _request(), False)
    assert refused.value.detail["code"] == agent_mtls.CERT_REQUIRED


# --- the Settings card ------------------------------------------------------


def _fleet():
    return agent_mtls_settings.FleetStatus(
        approved=1, presenting=0, not_presenting=1, expiring=0, expired=0,
        not_ready=[],
    )  # fmt: skip


@pytest.mark.parametrize(
    "existing, mode, default",
    [(True, "optional", "existing"), (False, "enforced", "applied")],
)
def test_the_card_shows_the_recommendation(store, monkeypatch, existing, mode, default):
    store["existing"] = existing
    agent_mtls_defaults.apply_new_install_defaults()
    monkeypatch.setattr(agent_mtls_settings, "_fleet", _fleet)
    monkeypatch.setattr(agent_mtls_settings, "_tenant", lambda: None)
    current = agent_mtls_settings.get_agent_certificates(_user="ops")
    assert current.mode == mode
    assert current.recommended_mode == "enforced"
    assert current.installation_default == default
    assert current.certificates_received is False
