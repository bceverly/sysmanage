# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pinned TLS for federation connections (ROADMAP 28.4).

The engines' httpx clients used to trust the system CA store.  Now a peer
publishes a statement of the TLS keys it serves, signed with its pinned
federation certificate, and the pinned transport refuses any other TLS key
before a single request byte is sent.  These tests run a real HTTPS server.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import asyncio
import base64
import datetime
import http.server
import json
import ssl
import threading
import time

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from backend.config import config as config_module
from backend.security.agent_mtls import spki_sha256
from backend.services import federation_transport_pin as pin
from tests.federation_crypto import make_rsa_identity, rsa_sign

POST_PATH = "/api/v1/federation/site/policies"


def _tls_identity(tmp_path, name):
    """A self-signed TLS server cert + key on disk, and its SPKI hash."""
    key = ec.generate_private_key(ec.SECP384R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / f"{name}.crt", tmp_path / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_path), str(key_path), spki_sha256(cert)


def make_statement(fed_key, spki, *, expires_in=3600):
    now = int(time.time())
    statement = json.dumps(
        {"v": 1, "spki_sha256": spki, "issued_at": now, "expires_at": now + expires_in}
    ).encode()
    return {
        "statement": base64.b64encode(statement).decode(),
        "signature": rsa_sign(fed_key, pin._CONTEXT + statement),
    }


class _Server:
    """A real HTTPS peer: serves a transport statement and records POSTs."""

    def __init__(self, cert_path, key_path):
        self.statement = {}
        self.posts = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _answer(self, code, payload):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                if self.path == pin.PIN_PATH:
                    self._answer(200, outer.statement)
                else:
                    self._answer(404, {"detail": "Not Found"})

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                outer.posts.append(self.rfile.read(length))
                self._answer(200, {"ok": True})

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert_path, key_path)
        self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"https://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture(scope="module")
def federation_identity():
    """The peer's federation identity (what the other side pinned)."""
    return make_rsa_identity("site-federation")


@pytest.fixture(scope="module")
def other_identity():
    return make_rsa_identity("someone-else")


@pytest.fixture(autouse=True)
def _fresh_cache():
    pin.forget()
    yield
    pin.forget()


@pytest.fixture
def peer(tmp_path):
    cert_path, key_path, spki = _tls_identity(tmp_path, "real")
    server = _Server(cert_path, key_path)
    server.spki = spki
    yield server
    server.close()


def _post(url, cert_pem):
    with httpx.Client(transport=pin.PinnedTransport(), timeout=10) as client:
        return client.post(
            url + POST_PATH,
            content=b'{"secret": "value"}',
            extensions=pin.request_extensions(cert_pem),
        )


class TestStatement:
    def test_round_trip(self, federation_identity):
        key, cert = federation_identity
        spki, _expires = pin.verify_statement(make_statement(key, ["AB" * 32]), cert)
        assert spki == ["ab" * 32]

    def test_signed_by_another_certificate_is_refused(
        self, federation_identity, other_identity
    ):
        _key, cert = federation_identity
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(make_statement(other_identity[0], ["ab"]), cert)

    def test_expired_is_refused(self, federation_identity):
        key, cert = federation_identity
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(make_statement(key, ["ab"], expires_in=-5), cert)

    def test_empty_is_refused(self, federation_identity):
        key, cert = federation_identity
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(make_statement(key, []), cert)

    def test_tampered_is_refused(self, federation_identity):
        key, cert = federation_identity
        document = make_statement(key, ["ab"])
        claims = json.loads(base64.b64decode(document["statement"]))
        claims["spki_sha256"] = ["cd"]
        document["statement"] = base64.b64encode(json.dumps(claims).encode()).decode()
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(document, cert)

    def test_a_request_signature_is_not_a_statement(self, federation_identity):
        """Domain separation: bytes signed without the transport context
        (e.g. a request body) never verify as a statement."""
        key, cert = federation_identity
        document = make_statement(key, ["ab"])
        statement = base64.b64decode(document["statement"])
        document["signature"] = rsa_sign(key, statement)
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(document, cert)

    def test_server_publishes_its_served_keys(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            config_module,
            "get_federation_tls_cert_file",
            lambda: str(tmp_path / "identity-cert.pem"),
        )
        monkeypatch.setattr(
            config_module,
            "get_federation_identity_key_file",
            lambda: str(tmp_path / "identity.key"),
        )
        monkeypatch.setattr(
            "backend.security.agent_mtls.served_tls_spki", lambda: ["ef" * 32]
        )
        from backend.services import federation_identity_service as identity_svc

        document = pin.transport_statement()
        own_cert = identity_svc.get_federation_tls_cert_pem()
        assert pin.verify_statement(document, own_cert)[0] == ["ef" * 32]

    def test_no_served_keys_means_no_statement(self, monkeypatch):
        monkeypatch.setattr("backend.security.agent_mtls.served_tls_spki", list)
        assert pin.transport_statement() is None


class TestPinnedTransport:
    def test_the_named_key_is_accepted(self, peer, federation_identity):
        key, cert = federation_identity
        peer.statement = make_statement(key, [peer.spki])
        response = _post(peer.url, cert)
        assert response.status_code == 200
        assert peer.posts == [b'{"secret": "value"}']

    def test_a_substituted_certificate_is_refused_before_sending(
        self, tmp_path, federation_identity
    ):
        """MITM: the server presents a key the statement does not name (the
        statement it relays is the real peer's, which it cannot forge)."""
        key, cert = federation_identity
        cert_path, key_path, _spki = _tls_identity(tmp_path, "intruder")
        intruder = _Server(cert_path, key_path)
        try:
            intruder.statement = make_statement(key, ["00" * 32])
            with pytest.raises(httpx.ConnectError):
                _post(intruder.url, cert)
            assert not intruder.posts  # the secret never left
        finally:
            intruder.close()

    def test_a_statement_signed_by_the_intruder_is_refused(
        self, peer, federation_identity, other_identity
    ):
        _key, cert = federation_identity
        peer.statement = make_statement(other_identity[0], [peer.spki])
        with pytest.raises(httpx.ConnectError):
            _post(peer.url, cert)
        assert not peer.posts

    def test_a_peer_without_a_statement_is_refused(self, peer, federation_identity):
        peer.statement = {}
        with pytest.raises(httpx.ConnectError):
            _post(peer.url, federation_identity[1])
        assert not peer.posts

    def test_a_request_without_a_pinned_certificate_is_refused(self, peer):
        with httpx.Client(transport=pin.PinnedTransport(), timeout=10) as client:
            with pytest.raises(httpx.ConnectError):
                client.post(peer.url + POST_PATH, content=b"{}")
        assert not peer.posts

    def test_plain_http_is_refused(self, federation_identity):
        with pytest.raises(httpx.ConnectError):
            _post("http://127.0.0.1:9", federation_identity[1])

    def test_async_transport(self, peer, tmp_path, federation_identity):
        key, cert = federation_identity
        peer.statement = make_statement(key, [peer.spki])

        async def run(url):
            async with httpx.AsyncClient(
                transport=pin.PinnedAsyncTransport(), timeout=10
            ) as client:
                return await client.post(
                    url + POST_PATH,
                    content=b"{}",
                    extensions=pin.request_extensions(cert),
                )

        assert asyncio.run(run(peer.url)).status_code == 200
        cert_path, key_path, _spki = _tls_identity(tmp_path, "intruder")
        intruder = _Server(cert_path, key_path)
        try:
            intruder.statement = make_statement(key, [peer.spki])
            with pytest.raises(httpx.ConnectError):
                asyncio.run(run(intruder.url))
            assert not intruder.posts
        finally:
            intruder.close()

    def test_a_refused_key_is_fetched_again_next_time(self, peer, federation_identity):
        """After a key renewal the peer's new statement is picked up: a
        refused connection drops the cached statement."""
        key, cert = federation_identity
        peer.statement = make_statement(key, ["00" * 32])
        with pytest.raises(httpx.ConnectError):
            _post(peer.url, cert)
        peer.statement = make_statement(key, [peer.spki])
        assert _post(peer.url, cert).status_code == 200


class TestClientKwargs:
    def test_enforced_gets_the_pinned_transport(self, monkeypatch):
        monkeypatch.setattr(
            config_module, "federation_enforce_cert_pinning", lambda: True
        )
        assert isinstance(pin.client_kwargs()["transport"], pin.PinnedAsyncTransport)
        assert isinstance(pin.client_kwargs(False)["transport"], pin.PinnedTransport)

    def test_development_box_keeps_the_system_store(self, monkeypatch):
        monkeypatch.setattr(
            config_module, "federation_enforce_cert_pinning", lambda: False
        )
        assert not pin.client_kwargs()


class TestRoute:
    def test_answers_the_statement(self, monkeypatch):
        from backend.api import federation_identity

        monkeypatch.setattr(
            pin, "transport_statement", lambda: {"statement": "s", "signature": "g"}
        )
        answer = federation_identity.get_transport_pin()
        assert (answer.statement, answer.signature) == ("s", "g")

    def test_no_statement_is_503_with_the_reason(self, monkeypatch):
        from fastapi import HTTPException

        from backend.api import federation_identity

        monkeypatch.setattr(pin, "transport_statement", lambda: None)
        with pytest.raises(HTTPException) as caught:
            federation_identity.get_transport_pin()
        assert caught.value.status_code == 503
        assert "HTTPS" in caught.value.detail


# --- the ML-DSA-87 signature beside the classical one (28.18, 2026-12-26) ---

from backend.security import pq_channel, pq_cosign  # noqa: E402

needs_mldsa = pytest.mark.skipif(
    pq_channel.modules() is None, reason="no ML-DSA on this host"
)


def _identity_text(pq_key):
    """A peer's two-block identity key text: Ed25519, then ML-DSA-87."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: PLC0415
        Ed25519PrivateKey,
    )

    ed = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    return pq_cosign.key_text(ed, pq_cosign.public_raw(pq_key))


def pq_statement(fed_key, pq_key, spki, **kwargs):
    document = make_statement(fed_key, spki, **kwargs)
    statement = base64.b64decode(document["statement"])
    document["pq_signature"] = pq_cosign.sign(pq_key, pin.PQ_CONTEXT, statement)
    return document


@pytest.fixture(scope="module")
def pq_keys(tmp_path_factory):
    if pq_channel.modules() is None:
        pytest.skip("no ML-DSA on this host")
    base = tmp_path_factory.mktemp("pq")
    return (
        pq_cosign.load_or_create_key(str(base / "peer-mldsa.key")),
        pq_cosign.load_or_create_key(str(base / "other-mldsa.key")),
    )


@needs_mldsa
class TestPQStatement:
    def test_a_pq_signed_statement_verifies_against_the_identity_key(
        self, federation_identity, pq_keys
    ):
        key, cert = federation_identity
        document = pq_statement(key, pq_keys[0], ["ab"])
        spki, _ = pin.verify_statement(
            document, cert, peer_identity_pem=_identity_text(pq_keys[0])
        )
        assert spki == ["ab"]

    def test_a_pq_signature_by_another_key_is_refused(
        self, federation_identity, pq_keys
    ):
        key, cert = federation_identity
        document = pq_statement(key, pq_keys[1], ["ab"])
        with pytest.raises(pin.TransportPinError, match="does not verify"):
            pin.verify_statement(
                document, cert, peer_identity_pem=_identity_text(pq_keys[0])
            )

    def test_a_pq_signature_over_other_bytes_is_refused(
        self, federation_identity, pq_keys
    ):
        """Domain separation: the enrollment proof's ML-DSA context, or no
        context, never verifies as a transport statement."""
        key, cert = federation_identity
        document = make_statement(key, ["ab"])
        statement = base64.b64decode(document["statement"])
        document["pq_signature"] = pq_cosign.sign(
            pq_keys[0], b"sysmanage-federation-enroll-pq-v1\n", statement
        )
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(
                document, cert, peer_identity_pem=_identity_text(pq_keys[0])
            )

    def test_a_malformed_pq_signature_is_refused_whatever_is_pinned(
        self, federation_identity
    ):
        key, cert = federation_identity
        document = make_statement(key, ["ab"])
        document["pq_signature"] = "not base64!"
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(document, cert)

    def test_classical_only_is_accepted_in_the_dual_window(
        self, federation_identity, pq_keys
    ):
        key, cert = federation_identity
        assert pin.verify_statement(
            make_statement(key, ["ab"]),
            cert,
            peer_identity_pem=_identity_text(pq_keys[0]),
        )[0] == ["ab"]
        # ...and a PQ-signed one with no ML-DSA key pinned for the peer.
        assert pin.verify_statement(pq_statement(key, pq_keys[0], ["ab"]), cert)[0] == [
            "ab"
        ]

    def test_required_refuses_a_statement_without_one(
        self, federation_identity, pq_keys, monkeypatch
    ):
        monkeypatch.setattr(pin, "REQUIRE_PQ_TRANSPORT_SIGNATURE", True)
        key, cert = federation_identity
        with pytest.raises(pin.TransportPinError, match="required"):
            pin.verify_statement(
                make_statement(key, ["ab"]),
                cert,
                peer_identity_pem=_identity_text(pq_keys[0]),
            )

    def test_server_signs_with_its_identity_ml_dsa_key(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            config_module,
            "get_federation_tls_cert_file",
            lambda: str(tmp_path / "identity-cert.pem"),
        )
        monkeypatch.setattr(
            config_module,
            "get_federation_identity_key_file",
            lambda: str(tmp_path / "identity.key"),
        )
        monkeypatch.setattr(
            "backend.security.agent_mtls.served_tls_spki", lambda: ["ef" * 32]
        )
        from backend.services import federation_identity_service as identity_svc

        document = pin.transport_statement()
        assert document["pq_signature_algorithm"] == "ML-DSA-87"
        own_cert = identity_svc.get_federation_tls_cert_pem()
        own_identity = identity_svc.get_federation_identity_public_key_pem()
        assert pq_cosign.pq_public_from_text(own_identity)
        assert pin.verify_statement(document, own_cert, peer_identity_pem=own_identity)[
            0
        ] == ["ef" * 32]
        # Signed by THIS server's identity key: another's does not verify it.
        other = pq_cosign.load_or_create_key(str(tmp_path / "x-mldsa.key"))
        with pytest.raises(pin.TransportPinError):
            pin.verify_statement(
                document, own_cert, peer_identity_pem=_identity_text(other)
            )

    def test_no_ml_dsa_key_still_publishes_the_classical_statement(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(
            config_module,
            "get_federation_tls_cert_file",
            lambda: str(tmp_path / "identity-cert.pem"),
        )
        monkeypatch.setattr(
            "backend.security.agent_mtls.served_tls_spki", lambda: ["ef" * 32]
        )
        monkeypatch.setattr(pin, "_pq_sign", lambda _statement: None)
        document = pin.transport_statement()
        assert "pq_signature" not in document and document["signature"]


@needs_mldsa
class TestPQPinnedTransport:
    def _post(self, url, cert, identity):
        with httpx.Client(transport=pin.PinnedTransport(), timeout=10) as client:
            return client.post(
                url + POST_PATH,
                content=b'{"secret": "value"}',
                extensions=pin.request_extensions(cert, identity),
            )

    def test_a_good_pq_statement_connects(self, peer, federation_identity, pq_keys):
        key, cert = federation_identity
        peer.statement = pq_statement(key, pq_keys[0], [peer.spki])
        response = self._post(peer.url, cert, _identity_text(pq_keys[0]))
        assert response.status_code == 200

    def test_a_bad_pq_signature_is_refused_before_sending(
        self, peer, federation_identity, pq_keys
    ):
        key, cert = federation_identity
        peer.statement = pq_statement(key, pq_keys[1], [peer.spki])
        with pytest.raises(httpx.ConnectError):
            self._post(peer.url, cert, _identity_text(pq_keys[0]))
        assert not peer.posts

    def test_extensions_carry_the_identity_only_when_given(self):
        assert pin.PEER_IDENTITY_EXTENSION not in pin.request_extensions("c")
        assert pin.request_extensions("c", "k")[pin.PEER_IDENTITY_EXTENSION] == "k"


class TestPQRoute:
    def test_answers_the_pq_signature(self, monkeypatch):
        from backend.api import federation_identity

        monkeypatch.setattr(
            pin,
            "transport_statement",
            lambda: {
                "statement": "s",
                "signature": "g",
                "pq_signature_algorithm": "ML-DSA-87",
                "pq_signature": "p",
            },
        )
        answer = federation_identity.get_transport_pin()
        assert (answer.pq_signature_algorithm, answer.pq_signature) == (
            "ML-DSA-87",
            "p",
        )
