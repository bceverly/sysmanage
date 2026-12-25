# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The ML-DSA-87 enrollment proof beside the Ed25519 one (ROADMAP 28.18).

Each federation server has an ML-DSA-87 identity key beside its Ed25519 one;
the identity key text the operator copies holds both, the enrollment proof is
signed with both, and the peer checks the post-quantum proof against the
ML-DSA block of the key it registered.  Classical-only proofs (an older peer,
or a key registered before the layer) are accepted in the window; a present
but bad post-quantum proof refuses enrollment."""

# pylint: disable=missing-function-docstring,redefined-outer-name

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from backend.persistence import models  # noqa: F401  # register all models
from backend.persistence.db import Base
from backend.security import pq_channel, pq_cosign
from backend.services import federation_coordinator_service as csvc
from backend.services import federation_identity_service as idsvc
from backend.services import federation_site_service as ssvc
from tests.federation_crypto import make_self_signed_cert

pytestmark = pytest.mark.skipif(
    pq_channel.modules() is None, reason="no ML-DSA on this host"
)


@pytest.fixture
def session():
    engine = sa.create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        with sessionmaker(bind=engine, expire_on_commit=False)() as s:
            yield s
    finally:
        engine.dispose()


@pytest.fixture
def identity(tmp_path, monkeypatch):
    """THIS server's identity keys under tmp_path; returns the key text."""
    path = str(tmp_path / "federation" / "identity-ed25519.pem")
    monkeypatch.setattr(
        idsvc.config_module, "get_federation_identity_key_file", lambda: path
    )
    monkeypatch.setattr(
        idsvc.config_module,
        "get_federation_peer_public_key_dir",
        lambda: str(tmp_path / "peers"),
    )
    idsvc.ensure_federation_identity_keypair()
    return idsvc.get_federation_identity_public_key_pem()


def _proofs(role, cert):
    return (
        idsvc.build_enrollment_proof(role=role, tls_cert_pem=cert),
        idsvc.build_enrollment_pq_proof(role=role, tls_cert_pem=cert),
    )


def test_identity_key_text_has_both_blocks(identity):
    assert pq_cosign.pq_public_from_text(identity) is not None
    assert idsvc.get_federation_identity_pq_fingerprint() == pq_cosign.fingerprint(
        pq_cosign.pq_public_from_text(identity)
    )
    # The Ed25519 fingerprint operators compare is unchanged by the second block.
    assert idsvc.fingerprint_of_public_pem(identity) == idsvc.fingerprint_of_public_pem(
        pq_cosign.classical_pem_from_text(identity)
    )


def test_both_proofs_verify(identity):
    cert = make_self_signed_cert("me")
    ed, pq = _proofs("site", cert)
    assert pq
    assert idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=identity,
        pq_signature_b64=pq,
    )


def test_pq_proof_over_another_cert_is_refused(identity):
    cert = make_self_signed_cert("me")
    other = make_self_signed_cert("mitm")
    ed, _pq = _proofs("site", cert)
    _ed2, pq_other = _proofs("site", other)
    assert not idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=identity,
        pq_signature_b64=pq_other,
    )


def test_pq_proof_for_another_role_is_refused(identity):
    cert = make_self_signed_cert("me")
    ed, _ = _proofs("site", cert)
    _, pq_coord = _proofs("coordinator", cert)
    assert not idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=identity,
        pq_signature_b64=pq_coord,
    )


def test_garbled_pq_proof_is_refused(identity):
    cert = make_self_signed_cert("me")
    ed, _ = _proofs("site", cert)
    assert not idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=identity,
        pq_signature_b64="AAAA",
    )


def test_classical_only_proof_accepted_in_window_refused_when_required(
    identity, monkeypatch
):
    cert = make_self_signed_cert("me")
    ed, _ = _proofs("site", cert)
    kwargs = dict(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=identity,
    )
    assert idsvc.verify_enrollment_proof(**kwargs)
    monkeypatch.setattr(idsvc, "REQUIRE_PQ_ENROLLMENT_PROOF", True)
    assert not idsvc.verify_enrollment_proof(**kwargs)


def test_key_registered_before_the_layer_accepts_new_proofs(identity):
    cert = make_self_signed_cert("me")
    ed, pq = _proofs("site", cert)
    assert idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64=ed,
        peer_identity_public_pem=pq_cosign.classical_pem_from_text(identity),
        pq_signature_b64=pq,
    )


def test_bad_ed25519_still_refuses_whatever_the_pq_proof(identity):
    cert = make_self_signed_cert("me")
    _, pq = _proofs("site", cert)
    assert not idsvc.verify_enrollment_proof(
        role="site",
        tls_cert_pem=cert,
        signature_b64="AAAA",
        peer_identity_public_pem=identity,
        pq_signature_b64=pq,
    )


def test_trusted_peer_import_keeps_the_mldsa_block(identity, tmp_path):
    row = idsvc.import_federation_peer("peer", identity)
    stored = (tmp_path / "peers" / "peer.pub").read_text()
    assert pq_cosign.pq_public_from_text(stored) == pq_cosign.pq_public_from_text(
        identity
    )
    assert row["fingerprint"] == idsvc.fingerprint_of_public_pem(identity)
    assert idsvc.list_federation_peers()[0]["fingerprint"] == row["fingerprint"]


def test_coordinator_completes_enrollment_with_both_proofs(session, identity):
    """The site's two-block key registered at the coordinator; the site sends
    both proofs (the engine forwards identity_proof_pq_b64)."""
    cert = make_self_signed_cert("site")
    _site, token = ssvc.create_site(
        session, name="s1", url="https://s1", site_identity_public_key_pem=identity
    )
    ed, pq = _proofs("site", cert)
    site, _bearer, _out = ssvc.complete_enrollment(
        session,
        plaintext_token=token,
        tls_cert_pem=cert,
        identity_proof_b64=ed,
        identity_proof_pq_b64=pq,
    )
    assert site.status == ssvc.STATUS_ENROLLED


def test_coordinator_refuses_a_bad_pq_proof(session, identity, tmp_path):
    cert = make_self_signed_cert("site")
    _site, token = ssvc.create_site(
        session, name="s2", url="https://s2", site_identity_public_key_pem=identity
    )
    ed, _ = _proofs("site", cert)
    other = pq_cosign.load_or_create_key(str(tmp_path / "other-mldsa.key"))
    message = idsvc.enrollment_proof_message(role="site", tls_cert_pem=cert)
    forged = pq_cosign.sign(other, idsvc.PQ_ENROLLMENT_PROOF_CONTEXT, message)
    with pytest.raises(ssvc.IdentityProofError):
        ssvc.complete_enrollment(
            session,
            plaintext_token=token,
            tls_cert_pem=cert,
            identity_proof_b64=ed,
            identity_proof_pq_b64=forged,
        )


def test_site_checks_the_coordinators_pq_proof(session, identity, tmp_path):
    cert = make_self_signed_cert("coord")
    csvc.start_enrollment(
        session,
        coordinator_url="https://c",
        coordinator_tls_cert_pem=cert,
        coordinator_identity_public_key_pem=identity,
    )
    session.commit()
    ed, pq = _proofs("coordinator", cert)
    assert csvc.verify_coordinator_identity_proof(
        session,
        coordinator_tls_cert_pem=cert,
        identity_proof_b64=ed,
        identity_proof_pq_b64=pq,
    )
    other = pq_cosign.load_or_create_key(str(tmp_path / "other-mldsa.key"))
    forged = pq_cosign.sign(
        other,
        idsvc.PQ_ENROLLMENT_PROOF_CONTEXT,
        idsvc.enrollment_proof_message(role="coordinator", tls_cert_pem=cert),
    )
    assert not csvc.verify_coordinator_identity_proof(
        session,
        coordinator_tls_cert_pem=cert,
        identity_proof_b64=ed,
        identity_proof_pq_b64=forged,
    )


def test_tls_cert_endpoint_serves_both_proofs(identity, tmp_path, monkeypatch):
    """GET /api/v1/federation/tls-cert: what an enrolling site fetches."""
    from backend.api import federation_identity as api  # noqa: PLC0415

    monkeypatch.setattr(
        idsvc.config_module,
        "get_federation_tls_cert_file",
        lambda: str(tmp_path / "federation" / "tls.pem"),
    )
    monkeypatch.setattr(api, "federation_identity_service", idsvc)
    response = api.get_tls_cert()
    assert response.identity_proof and response.identity_proof_pq
    assert (
        response.identity_pq_fingerprint
        == idsvc.get_federation_identity_pq_fingerprint()
    )
    assert idsvc.verify_enrollment_proof(
        role=response.identity_role,
        tls_cert_pem=response.cert_pem,
        signature_b64=response.identity_proof,
        peer_identity_public_pem=identity,
        pq_signature_b64=response.identity_proof_pq,
    )
    key = api.get_identity_key()
    assert key.pq_fingerprint == response.identity_pq_fingerprint
