# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A host whose name changed is renamed, not registered a second time.

Production, 2026-12-13: a resized DigitalOcean droplet came back as
"m70serialnumbers" instead of "m70serialnumbers.com" (cloud-init resets the
hostname at boot).  Registration matched hosts by name only, so a second,
pending host appeared beside the first, whose client certificate then
belonged to the wrong host and kept the agent out.

Certificates here are real, issued by the server's CA (a temporary one under
pytest) from certificate requests, as agents get them.
"""

from types import SimpleNamespace
from urllib.parse import quote

import pytest
from cryptography.hazmat.primitives import serialization
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import host_registration
from backend.persistence import models
from backend.persistence.db import Base
from backend.security import agent_identity, agent_mtls
from tests.test_agent_mtls import _csr

NONCE = "n" * 40


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(host_registration.AuditService, "log", lambda **_kw: None)
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=eng)
    with sessionmaker(bind=eng)() as session:
        yield session
    eng.dispose()


def _host(db, fqdn="m70serialnumbers.com", **extra):
    host = models.Host(fqdn=fqdn, active=True, approval_status="approved", **extra)
    db.add(host)
    db.commit()
    return host


def _certified(db, host):
    cert = agent_mtls.issue_from_csr(host, _csr())
    db.commit()
    return quote(cert.public_bytes(serialization.Encoding.PEM).decode())


def _registration(fqdn="m70serialnumbers", nonce=None):
    return SimpleNamespace(fqdn=fqdn, registration_nonce=nonce)


def test_the_name_still_finds_the_host(db):
    host = _host(db)
    found = host_registration.find_existing_host(
        db, _registration("m70serialnumbers.com")
    )
    assert found is host


def test_a_renamed_host_is_found_by_its_certificate_and_renamed(db):
    host = _host(db)
    header = _certified(db, host)
    found = host_registration.find_existing_host(db, _registration(), header)
    assert found is host
    assert host.fqdn == "m70serialnumbers"
    assert db.query(models.Host).count() == 1


def test_a_certificate_of_another_host_renames_nothing(db):
    other = _host(db, fqdn="other.example.com")
    header = _certified(db, other)
    other.certificate_serial = "replaced"  # no longer this certificate
    db.commit()
    assert host_registration.find_existing_host(db, _registration(), header) is None
    assert other.fqdn == "other.example.com"


def test_a_garbled_certificate_is_no_proof(db):
    _host(db)
    assert host_registration.find_existing_host(db, _registration(), "junk") is None


def test_an_unspent_nonce_finds_a_new_host_that_was_renamed(db):
    host = _host(
        db, registration_nonce_hash=agent_identity.registration_nonce_hash(NONCE)
    )
    found = host_registration.find_existing_host(db, _registration(nonce=NONCE))
    assert found is host and host.fqdn == "m70serialnumbers"


def test_no_proof_means_a_new_host(db):
    _host(db, registration_nonce_hash=agent_identity.registration_nonce_hash(NONCE))
    found = host_registration.find_existing_host(db, _registration(nonce="x" * 40))
    assert found is None
