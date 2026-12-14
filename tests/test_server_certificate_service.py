# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's certificate, and when the banner recommends a stronger one (28.29)."""

import types
import uuid
from datetime import datetime

import pytest

from backend.security import pq_cert_vendors
from backend.security import server_certificate as reader
from backend.services import post_quantum
from backend.services import server_certificate as service
from tests import server_cert_factory as factory


def _vendor(vid, status, trust="private", patterns=()):
    return {
        "id": vid,
        "name": vid.title(),
        "trust": trust,
        "status": status,
        "products": "ML-DSA certificates",
        "issuer_patterns": list(patterns),
        "sources": [{"url": f"https://{vid}.example/pq"}],
        "last_reviewed": "2026-12-14",
    }


LE = _vendor("letsencrypt", "announced", "public", ["Let's Encrypt", "ISRG"])
PRIVATE = _vendor("openbao", "available")
PUBLIC_PQ = _vendor("futureca", "available", "public", ["Future CA"])
ALL_CAN = {"can": 3, "cannot": 0, "unknown": 0, "blocking": []}


def _host(channel=None, library=None, fqdn="h.lab"):
    return types.SimpleNamespace(
        id=uuid.uuid4(), fqdn=fqdn, pq_channel=channel, tls_library=library
    )


@pytest.mark.parametrize(
    "channel,library,verdict",
    [
        ("authenticated", "OpenSSL 3.5.5 27 Jan 2026", "can"),
        ("authenticated", "OpenSSL 3.6.0", "can"),
        ("authenticated", "OpenSSL 3.0.13 30 Jan 2024", "cannot"),
        ("authenticated", "LibreSSL 4.2.0", "cannot"),
        ("authenticated", None, "unknown"),
        ("none", "OpenSSL 3.5.5", "cannot"),
        (None, "OpenSSL 3.5.5", "unknown"),
    ],
)
def test_an_agent_counts_only_with_the_channel_and_a_capable_tls_library(
    channel, library, verdict
):
    assert service.agent_capability(_host(channel, library)) == verdict


def test_the_tally_lists_only_the_agents_holding_the_switch_back():
    tally = service.AgentTally()
    tally.add(_host("authenticated", "OpenSSL 3.5.5", "ok.lab"), None)
    tally.add(_host("none", "OpenSSL 3.0.2", "old.lab"), "t1")
    tally.add(_host(None, None, "silent.lab"), None)
    result = tally.result()
    assert (result["can"], result["cannot"], result["unknown"]) == (1, 1, 1)
    assert [row["fqdn"] for row in result["blocking"]] == ["old.lab", "silent.lab"]
    assert result["blocking"][0]["tenant_id"] == "t1"


def _report(leaf_kind="p256", issuer="R11", org="Let's Encrypt", self_signed=False):
    if self_signed:
        chain = [factory.certificate(factory.key(leaf_kind))]
    else:
        leaf, intermediate, _ = factory.chain(
            leaf_kind=leaf_kind, issuer=issuer, org=org
        )
        chain = [leaf, intermediate]
    return reader.analyze(chain, "handshake", factory.NOW)


def _view(monkeypatch, report, vendors, agents=None, shown=True):
    monkeypatch.setattr(service, "cached", lambda: report)
    monkeypatch.setattr(service, "banner_shown", lambda: shown)
    return service.view(agents or ALL_CAN, vendors)


def test_no_banner_for_a_lets_encrypt_certificate_while_lets_encrypt_has_only_announced(
    monkeypatch,
):
    view = _view(monkeypatch, _report(), [LE, PRIVATE])
    assert view["issuer_vendor"]["id"] == "letsencrypt"
    # A public certificate is compared with public offers only: a private
    # CA's ML-DSA certificate would not be trusted by browsers.
    assert view["available"] == []
    assert view["kind"] is None


def test_the_issuer_offering_it_is_named(monkeypatch):
    view = _view(monkeypatch, _report(issuer="FC1", org="Future CA"), [LE, PUBLIC_PQ])
    assert view["kind"] == "issuer_offers"
    assert view["issuer_vendor"]["name"] == "Futureca"


def test_another_vendor_offering_it(monkeypatch):
    view = _view(monkeypatch, _report(), [dict(LE), PUBLIC_PQ])
    assert view["kind"] == "pq_available"
    assert [v["id"] for v in view["available"]] == ["futureca"]


def test_only_a_public_ca_raises_the_banner(monkeypatch):
    """Bryan 2026-12-14: private CA products alone never raise it, even for
    a self-signed certificate; a public CA's offer does."""
    view = _view(monkeypatch, _report(self_signed=True), [LE, PRIVATE])
    assert view["issuer_vendor"] is None
    assert view["kind"] is None
    assert any(v["id"] == PRIVATE["id"] for v in view["vendors"])  # card lists it
    view = _view(monkeypatch, _report(self_signed=True), [LE, PRIVATE, PUBLIC_PQ])
    assert view["kind"] == "pq_available"


def test_agents_that_cannot_validate_ml_dsa_come_first(monkeypatch):
    agents = {"can": 2, "cannot": 1, "unknown": 1, "blocking": [{"fqdn": "old.lab"}]}
    view = _view(
        monkeypatch, _report(issuer="FC1", org="Future CA"), [PUBLIC_PQ], agents
    )
    assert view["kind"] == "agents_first"
    assert view["agents"]["blocking"] == [{"fqdn": "old.lab"}]


def test_a_certificate_below_classical_guidance_is_named_first(monkeypatch):
    from pathlib import Path  # pylint: disable=import-outside-toplevel

    from cryptography import x509  # pylint: disable=import-outside-toplevel

    legacy = (
        Path(__file__).parent / "fixtures" / "server_certificate" / "rsa1024-sha1.pem"
    )
    report = reader.analyze(
        [x509.load_pem_x509_certificate(legacy.read_bytes())], "file"
    )
    view = _view(monkeypatch, report, [LE])  # nothing post-quantum available
    assert view["kind"] == "weak"


def test_nothing_known_means_no_banner(monkeypatch):
    assert _view(monkeypatch, None, [PUBLIC_PQ])["kind"] is None
    assert (
        _view(monkeypatch, {"error": "handshake_failed"}, [PUBLIC_PQ])["kind"] is None
    )


def test_a_post_quantum_certificate_needs_no_banner():
    report = {"leaf": {}, "strength": reader.POST_QUANTUM, "weaknesses": []}
    assert service.banner_kind(report, None, [PUBLIC_PQ], ALL_CAN) is None


def test_the_yaml_key_hides_the_banner_but_not_the_facts(monkeypatch):
    view = _view(monkeypatch, _report(), [PUBLIC_PQ], shown=False)
    assert view["kind"] == "pq_available"
    assert view["banner"] is False


@pytest.mark.parametrize(
    "security, expected",
    [({"server_certificate_banner": False}, False), ({}, True), (None, True)],
)
def test_the_banner_key_comes_from_sysmanage_yaml(monkeypatch, security, expected):
    from backend.config import (
        config as config_module,
    )  # pylint: disable=import-outside-toplevel

    monkeypatch.setitem(config_module.config, "security", security)
    assert config_module.is_server_certificate_banner_shown() is expected


def test_refresh_keeps_what_the_handshake_saw(monkeypatch):
    leaf, intermediate, _ = factory.chain()
    saved = {}
    monkeypatch.setattr(service, "_target", lambda: ("127.0.0.1", 443, "console.lab"))
    monkeypatch.setattr(service, "_app_config", lambda: {})
    monkeypatch.setattr(reader, "configured_files", lambda _config: [])
    monkeypatch.setattr(
        reader,
        "handshake",
        lambda *_a: [leaf.public_bytes(_der()), intermediate.public_bytes(_der())],
    )
    monkeypatch.setattr(service.settings_service, "set_setting", saved.__setitem__)
    report = service.refresh(factory.NOW)
    assert report["source"] == "handshake"
    assert report["leaf"]["issuer_cn"] == "R11"
    assert report["error"] is None
    assert saved[service.REPORT_SETTING] is report


def _der():
    from cryptography.hazmat.primitives import (
        serialization,
    )  # pylint: disable=import-outside-toplevel

    return serialization.Encoding.DER


def test_refresh_falls_back_to_the_configured_file(monkeypatch, tmp_path):
    leaf, intermediate, _ = factory.chain()
    bundle = tmp_path / "server.crt"
    bundle.write_bytes(factory.pem(leaf, intermediate))
    saved = {}

    def refused(*_args):
        raise ConnectionRefusedError("nginx is down")

    monkeypatch.setattr(service, "_target", lambda: ("127.0.0.1", 443, "console.lab"))
    monkeypatch.setattr(service, "_app_config", lambda: {})
    monkeypatch.setattr(reader, "configured_files", lambda _config: [str(bundle)])
    monkeypatch.setattr(reader, "handshake", refused)
    monkeypatch.setattr(service.settings_service, "set_setting", saved.__setitem__)
    report = service.refresh(factory.NOW)
    assert report["source"] == "file"
    assert len(report["chain"]) == 1


def test_refresh_says_why_when_nothing_could_be_read(monkeypatch):
    saved = {}
    monkeypatch.setattr(service, "_target", lambda: None)
    monkeypatch.setattr(service, "_app_config", lambda: {})
    monkeypatch.setattr(reader, "configured_files", lambda _config: [])
    monkeypatch.setattr(service.settings_service, "set_setting", saved.__setitem__)
    report = service.refresh(factory.NOW)
    assert report["error"] == "no_https_name"
    assert "leaf" not in report


def test_the_shipped_vendor_list_is_valid_and_matches_real_issuers():
    vendors = pq_cert_vendors.load()
    leaf = {"issuer": "CN=YE1,O=Let's Encrypt,C=US", "self_signed": False}
    assert pq_cert_vendors.issuer_vendor(leaf, vendors)["id"] == "letsencrypt"
    gts = {"issuer": "CN=WR2,O=Google Trust Services,C=US", "self_signed": False}
    assert pq_cert_vendors.issuer_vendor(gts, vendors)["id"] == "google_trust_services"
    assert (
        pq_cert_vendors.issuer_vendor({"issuer": "CN=x", "self_signed": True}, vendors)
        is None
    )
    letsencrypt = next(v for v in vendors if v["id"] == "letsencrypt")
    assert letsencrypt["status"] == "announced"
    assert str(letsencrypt["target_date"]) == "2027-02-28"


@pytest.mark.parametrize(
    "data, message",
    [
        ({}, "top-level 'vendors'"),
        ({"vendors": [{"id": "x"}]}, "lacks"),
        ({"vendors": [dict(PRIVATE, status="soon")]}, "status must be"),
        ({"vendors": [dict(PRIVATE, trust="maybe")]}, "trust must be"),
        ({"vendors": [PRIVATE, PRIVATE]}, "appears twice"),
        ({"vendors": [dict(PRIVATE, sources=[{"url": "http://x"}])]}, "https url"),
    ],
)
def test_a_malformed_vendor_list_is_refused(data, message):
    with pytest.raises(pq_cert_vendors.VendorFileError, match=message):
        pq_cert_vendors.validate(data)


def test_the_fleet_pass_counts_ml_dsa_capability_and_summary_hands_it_on(monkeypatch):
    from sqlalchemy import create_engine  # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm import sessionmaker  # pylint: disable=import-outside-toplevel

    from backend.persistence import models  # pylint: disable=import-outside-toplevel

    engine = create_engine("sqlite://")
    models.Host.__table__.create(engine)
    now = datetime(2026, 12, 14, 12, 0)
    session = sessionmaker(bind=engine)()
    for fqdn, channel, library in [
        ("new.lab", "authenticated", "OpenSSL 3.5.5"),
        ("old.lab", "none", "OpenSSL 3.0.13"),
    ]:
        session.add(
            models.Host(
                id=uuid.uuid4(),
                fqdn=fqdn,
                approval_status="approved",
                last_access=now,
                tls_group="X25519MLKEM768",
                active=True,
                pq_channel=channel,
                tls_library=library,
            )
        )
    session.commit()
    monkeypatch.setattr(
        post_quantum,
        "iter_host_databases",
        lambda: iter([("bootstrap", None, session)]),
    )
    agents = post_quantum.fleet(now)["certificate_agents"]
    assert (agents["can"], agents["cannot"], agents["unknown"]) == (1, 1, 0)
    assert [row["fqdn"] for row in agents["blocking"]] == ["old.lab"]
    engine.dispose()


def test_the_tick_starts_on_one_worker_in_every_edition(monkeypatch):
    started = []

    def fake_singleton(coro):
        started.append(coro)
        coro.close()
        return "task"

    monkeypatch.setattr(service, "_TASK", None)
    monkeypatch.setattr(service, "singleton_task", fake_singleton)
    assert service.start_if_licensed() == "task"
    assert len(started) == 1


def test_a_tick_that_cannot_start_is_not_fatal(monkeypatch):
    def no_loop(_coro):
        raise RuntimeError("no running event loop")

    monkeypatch.setattr(service, "_TASK", None)
    monkeypatch.setattr(service, "singleton_task", no_loop)
    assert service.start_if_licensed() is None
