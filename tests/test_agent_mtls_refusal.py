# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Why a host's agent is refused, recorded on the host (agent mutual TLS).

A host whose agent presented a certificate issued to a deleted host showed
only "down" for hours, with the reason in the agent's own log (nextcloud,
moved from a laptop to a VM, 2026-12-27).  Refusals are now recorded on the
host row, at most hourly for the same reason, and the next accepted
connection clears them.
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

from backend.api import agent_poll, message_handlers_core
from backend.security import agent_mtls, agent_reenroll


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=2)


def _host(**fields):
    defaults = {
        "id": uuid.uuid4(),
        "fqdn": "nextcloud.example.com",
        "approval_status": "approved",
        "certificate_serial": None,
        "previous_certificate_serial": None,
        "certificate_issued_at": None,
        "certificate_expires_at": None,
        "certificate_last_presented_at": None,
        "client_certificate": None,
        "certificate_refused_reason": None,
        "certificate_refused_at": None,
    }
    defaults.update(fields)
    return types.SimpleNamespace(**defaults)


def _csr():
    key = ec.generate_private_key(ec.SECP384R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "x")]))
        .sign(key, hashes.SHA256())
    )
    return csr.public_bytes(serialization.Encoding.PEM).decode()


def _header(cert):
    return quote(cert.public_bytes(serialization.Encoding.PEM).decode())


@pytest.fixture(autouse=True)
def _mode(monkeypatch):
    state = {"mode": agent_mtls.MODE_OPTIONAL}
    monkeypatch.setattr(agent_mtls, "mode_for_host", lambda _host_id: state["mode"])
    return state


@pytest.fixture
def moved():
    """The prod case: the old host was deleted, the agent registered again as
    a new host and kept presenting the old host's certificate."""
    deleted = _host()
    cert = agent_mtls.issue_from_csr(deleted, _csr(), now=_now())
    new = _host()
    agent_mtls.issue_from_csr(new, _csr(), now=_now())
    return new, _header(cert)


class _Db:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


def test_a_certificate_issued_to_another_host_is_recorded_as_wrong_host(moved):
    host, header = moved
    moment = _now()
    decision = agent_mtls.check_host(host, header, moment)
    assert not decision.allowed and decision.noted
    assert host.certificate_refused_reason == agent_mtls.WRONG_HOST
    assert host.certificate_refused_at == moment


def test_the_same_refusal_is_written_at_most_hourly(moved):
    host, header = moved
    moment = _now()
    agent_mtls.check_host(host, header, moment)
    again = agent_mtls.check_host(host, header, moment + timedelta(minutes=30))
    assert not again.allowed and not again.noted
    assert host.certificate_refused_at == moment
    later = moment + timedelta(hours=1, seconds=1)
    refreshed = agent_mtls.check_host(host, header, later)
    assert refreshed.noted and host.certificate_refused_at == later


def test_a_different_reason_is_written_at_once(_mode, moved):
    host, header = moved
    moment = _now()
    agent_mtls.check_host(host, header, moment)
    _mode["mode"] = agent_mtls.MODE_ENFORCED
    changed = agent_mtls.check_host(host, None, moment + timedelta(minutes=1))
    assert changed.noted
    assert host.certificate_refused_reason == agent_mtls.REFUSED_REQUIRED


def test_the_next_accepted_connection_clears_the_refusal(moved):
    host, header = moved
    agent_mtls.check_host(host, header, _now())
    # The agent discarded the old pair and got one for this host.
    cert = agent_mtls.issue_from_csr(host, _csr(), now=_now())
    accepted = agent_mtls.check_host(host, _header(cert), _now())
    assert accepted.allowed and accepted.noted
    assert host.certificate_refused_reason is None
    assert host.certificate_refused_at is None


def test_an_optional_connection_without_a_certificate_clears_it_too():
    host = _host(certificate_refused_reason="expired", certificate_refused_at=_now())
    decision = agent_mtls.check_host(host, None, _now())
    assert decision.allowed and decision.noted
    assert host.certificate_refused_reason is None


def test_nothing_to_clear_writes_nothing():
    decision = agent_mtls.check_host(_host(), None, _now())
    assert decision.allowed and not decision.noted


@pytest.mark.parametrize(
    "verdict,reason",
    [
        (agent_mtls.UNTRUSTED, "untrusted"),
        (agent_mtls.REVOKED, "revoked"),
        (agent_mtls.EXPIRED, "expired"),
        (agent_mtls.NONE, "required"),
        (agent_mtls.WRONG_HOST, "wrong_host"),
    ],
)
def test_each_refusal_records_its_reason(_mode, monkeypatch, verdict, reason):
    _mode["mode"] = agent_mtls.MODE_ENFORCED
    monkeypatch.setattr(agent_mtls, "verdict_for", lambda *_a: verdict)
    monkeypatch.setattr(
        agent_mtls.agent_mtls_defaults,
        "lift_unproven_enforcement",
        lambda *_a: False,
    )
    host = _host()
    decision = agent_mtls.check_host(host, None, _now())
    assert not decision.allowed
    assert host.certificate_refused_reason == reason
    assert reason in agent_mtls.REFUSED_REASONS


def test_rest_commits_the_refusal_before_refusing(moved):
    host, header = moved
    db = _Db()
    with pytest.raises(HTTPException) as refused:
        agent_poll._check_certificate(db, host, _request(header), False)
    assert refused.value.detail["code"] == agent_mtls.CERT_INVALID
    assert db.commits == 1
    assert host.certificate_refused_reason == agent_mtls.WRONG_HOST


def test_the_websocket_records_the_refusal(moved, monkeypatch):
    host, header = moved
    monkeypatch.setattr(message_handlers_core.AuditService, "log", lambda **_kw: None)
    connection = types.SimpleNamespace(client_cert_header=header)
    db = _Db()
    reply = message_handlers_core._certificate_refusal(
        db, connection, types.SimpleNamespace(host=host)
    )
    assert reply["error_type"] == agent_mtls.CERT_INVALID
    assert host.certificate_refused_reason == agent_mtls.WRONG_HOST
    assert db.commits >= 1


def _request(header=None):
    headers = {agent_mtls.CLIENT_CERT_HEADER: header} if header else {}
    return types.SimpleNamespace(headers=headers)


def test_refusal_fields_for_the_host_api():
    moment = datetime(2026, 12, 27, 9, 30)
    fields = agent_mtls.refusal_fields(
        _host(certificate_refused_reason="wrong_host", certificate_refused_at=moment)
    )
    assert fields == {
        "certificate_refused_reason": "wrong_host",
        "certificate_refused_at": "2026-12-27T09:30:00+00:00",
    }
    assert agent_mtls.refusal_fields(_host()) == {
        "certificate_refused_reason": None,
        "certificate_refused_at": None,
    }
    # Anything else in the column is never passed on as a reason.
    odd = _host(certificate_refused_reason="<b>", certificate_refused_at=moment)
    assert agent_mtls.refusal_fields(odd)["certificate_refused_reason"] is None
    # Rows without the columns (tests' stand-ins, older objects) are fine.
    assert agent_mtls.refusal_fields(object())["certificate_refused_reason"] is None


def test_reenroll_clears_a_recorded_refusal(monkeypatch):
    monkeypatch.setattr(agent_reenroll.host_credential, "issue", lambda _host: None)
    host = _host(
        certificate_refused_reason="revoked",
        certificate_refused_at=_now(),
        reenroll_code_hash=None,
        reenroll_code_expires_at=None,
        reenroll_code_by=None,
        registration_nonce_hash=None,
        agent_pq_key=None,
    )
    code, _expires = agent_reenroll.issue(host, "admin@example.com")
    assert agent_reenroll.redeem(host, code)
    assert host.certificate_refused_reason is None
    assert host.certificate_refused_at is None
