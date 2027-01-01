# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pinned TLS for federation connections (ROADMAP 28.4).

Federation requests are signed, but the HTTPS connections that carry them
used to trust whatever the system CA store trusts: anyone holding a
certificate a public (or a lab) CA issued for the peer's name could read a
secret lease on its way to a site, or answer for the peer.

The certificate each side pins at enrollment is its peer's federation
certificate (authenticated by the out-of-band identity key), not the TLS
certificate nginx serves, which usually changes at every renewal.  So, as
for agents (``agent_mtls.identity_document``), each server publishes a
statement naming the TLS public keys it serves now, signed with its
federation key::

    GET /api/v1/federation/transport-pin
    {"statement": base64(JSON {v, spki_sha256: [...], issued_at,
                              expires_at}),
     "signature": base64(sign("sysmanage-federation-transport-v1|" +
                              statement))}

Post-quantum layer (ROADMAP 28.18, 2026-12-26): the statement also carries
``pq_signature``, an ML-DSA-87 signature over
``"sysmanage-federation-transport-pq-v1\n" + statement`` made with the
server's ML-DSA-87 federation identity key -- the second block of the
identity key text the operator exchanged out of band.  A caller that passes
that text (``request_extensions(cert, identity_key)``) has it checked by
backend/security/pq_cosign.py's rules: a signature that is present must
verify (a malformed or wrong one refuses the connection); a missing one, or
no ML-DSA key pinned for the peer, is accepted on the classical signature
while ``REQUIRE_PQ_TRANSPORT_SIGNATURE`` is False.

A connecting engine fetches it (over any TLS: the signature, checked
against the pinned peer certificate, is what makes it trustworthy), and its
HTTP transport refuses, right after the TLS handshake and before a single
request byte is sent, a server whose public key the statement does not
name.  No CA chain or host name is consulted: the pin replaces both.  A
plain-HTTP peer URL is refused.  Every failure refuses the connection.

The pinned transports are used only where federation signatures are
enforced (``config.federation_enforce_cert_pinning``); an explicit
development box keeps the system CA store.
"""

from __future__ import annotations

import base64
import json
import logging
import ssl
import threading
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpcore
import httpx
from cryptography import x509

from backend.config import config as config_module
from backend.security import pq_cosign
from backend.services import federation_identity_service as identity_svc
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

PIN_PATH = "/api/v1/federation/transport-pin"
# The request extension that carries the peer's pinned federation
# certificate to the transport (httpx ``extensions=``).
PEER_CERT_EXTENSION = "sysmanage_federation_peer_cert"
# ...and the peer's identity key text, whose ML-DSA-87 block checks the
# statement's post-quantum signature (28.18).
PEER_IDENTITY_EXTENSION = "sysmanage_federation_peer_identity"

_CONTEXT = b"sysmanage-federation-transport-v1|"
PQ_CONTEXT = b"sysmanage-federation-transport-pq-v1\n"
# Flip once every federation peer has exchanged a two-block identity key:
# from then on a statement without a valid ML-DSA-87 signature is refused.
REQUIRE_PQ_TRANSPORT_SIGNATURE = False
STATEMENT_LIFETIME_SECONDS = 24 * 3600
# How long a verified statement is reused before it is fetched again.
_CACHE_SECONDS = 600
_MAX_STATEMENT_BYTES = 64 * 1024
_FETCH_TIMEOUT_SECONDS = 10.0


class TransportPinError(Exception):
    """The peer's TLS key could not be pinned or did not match."""


# --- the statement this server publishes -----------------------------------


def transport_statement(now: Optional[float] = None) -> Optional[dict]:
    """This server's signed statement of the TLS keys it serves, or None
    when it serves none (plain HTTP) or cannot sign."""
    from backend.security import agent_mtls  # noqa: PLC0415

    spki = agent_mtls.served_tls_spki()
    if not spki:
        return None
    issued = int(now if now is not None else time.time())
    statement = json.dumps(
        {
            "v": 1,
            "spki_sha256": spki,
            "issued_at": issued,
            "expires_at": issued + STATEMENT_LIFETIME_SECONDS,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    signature = identity_svc.sign_federation_request(_CONTEXT + statement)
    if not signature:
        return None
    document = {
        "statement": base64.b64encode(statement).decode("ascii"),
        "signature": signature,
    }
    pq_signature = _pq_sign(statement)
    if pq_signature:
        document["pq_signature_algorithm"] = pq_cosign.ALGORITHM
        document["pq_signature"] = pq_signature
    return document


def _pq_sign(statement: bytes) -> Optional[str]:
    """The ML-DSA-87 signature over the statement (base64), with this
    server's federation identity ML-DSA key; None when it has none (no
    ML-DSA in the crypto library) or cannot read it.  Never raises."""
    try:
        identity_svc.ensure_federation_identity_keypair()
        key = pq_cosign.load_key(
            pq_cosign.key_path_beside(config_module.get_federation_identity_key_file())
        )
        if key is None:
            return None
        return pq_cosign.sign(key, PQ_CONTEXT, statement)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Could not sign the transport statement with ML-DSA-87", exc_info=True
        )
        return None


def verify_statement(
    document: dict,
    peer_cert_pem: str,
    now: Optional[float] = None,
    peer_identity_pem: Optional[str] = None,
) -> Tuple[List[str], int]:
    """``(spki_sha256 list, expires_at)`` from a statement signed by the
    pinned peer certificate (and, when it carries one, an ML-DSA-87
    signature by the ML-DSA block of ``peer_identity_pem``); raises
    TransportPinError otherwise."""
    if not isinstance(document, dict):
        raise TransportPinError("the transport statement is not a JSON object")
    try:
        statement = base64.b64decode(
            str(document.get("statement") or ""), validate=True
        )
        claims = json.loads(statement)
    except ValueError as exc:  # binascii.Error and JSONDecodeError are ValueErrors
        raise TransportPinError("the transport statement is malformed") from exc
    if not identity_svc.verify_federation_request(
        _CONTEXT + statement, str(document.get("signature") or ""), peer_cert_pem
    ):
        raise TransportPinError(
            "the transport statement is not signed by the pinned federation "
            "certificate"
        )
    _check_pq(document, statement, peer_identity_pem)
    current = now if now is not None else time.time()
    spki = claims.get("spki_sha256") if isinstance(claims, dict) else None
    expires = claims.get("expires_at") if isinstance(claims, dict) else None
    if claims.get("v") != 1 or not isinstance(expires, int) or expires < current:
        raise TransportPinError("the transport statement is expired or unknown")
    if not isinstance(spki, list) or not spki:
        raise TransportPinError("the transport statement names no TLS key")
    return [str(item).strip().lower() for item in spki], expires


def _check_pq(document: dict, statement: bytes, peer_identity_pem) -> None:
    """The post-quantum signature beside the classical one (pq_cosign
    rules): refused when present and malformed or not verifying."""
    try:
        pq_cosign.check(
            pq_cosign.pq_public_from_text(peer_identity_pem or ""),
            document.get("pq_signature"),
            PQ_CONTEXT,
            statement,
            what="federation transport statement",
            required=REQUIRE_PQ_TRANSPORT_SIGNATURE,
        )
    except pq_cosign.PQSignatureError as exc:
        raise TransportPinError(str(exc)) from exc


# --- verified statements, per peer ------------------------------------------

_CACHE: Dict[Tuple[str, str], Tuple[List[str], float]] = {}
_CACHE_LOCK = threading.Lock()


def _origin(url: str) -> Tuple[str, str, int, str]:
    """``(scheme, host, port, base)`` of a peer URL; base keeps any path in
    front of ``/api/`` (a server mounted under a prefix)."""
    split = urlsplit(url)
    scheme = (split.scheme or "").lower()
    host = (split.hostname or "").lower()
    port = split.port or (443 if scheme == "https" else 80)
    path = split.path or ""
    index = path.find("/api/")
    prefix = path[:index] if index >= 0 else path.rstrip("/")
    return scheme, host, port, f"{scheme}://{split.netloc}{prefix}"


def _cache_key(
    url: str, peer_cert_pem: str, peer_identity_pem: Optional[str] = None
) -> Tuple[str, str]:
    _scheme, host, port, _base = _origin(url)
    pinned = identity_svc.tls_cert_fingerprint(peer_cert_pem)
    pq = identity_svc.fingerprint_of_pq_public_text(peer_identity_pem)
    return f"{host}:{port}", f"{pinned}|{pq or ''}"


def _cached(key) -> Optional[List[str]]:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
    if entry and entry[1] > time.monotonic():
        return entry[0]
    return None


def _remember(key, spki: List[str], expires_at: int) -> None:
    lifetime = min(_CACHE_SECONDS, max(0, expires_at - int(time.time())))
    with _CACHE_LOCK:
        _CACHE[key] = (spki, time.monotonic() + lifetime)


def forget(url: Optional[str] = None) -> None:
    """Drop cached statements (all, or those of ``url``'s host and port)."""
    with _CACHE_LOCK:
        if url is None:
            _CACHE.clear()
            return
        _scheme, host, port, _base = _origin(url)
        for key in [k for k in _CACHE if k[0] == f"{host}:{port}"]:
            del _CACHE[key]


def _require_https(url: str) -> None:
    if _origin(url)[0] != "https":
        raise TransportPinError(
            "federation peers must be reached over https (the URL is "
            f"{sanitize_log(url)})"
        )


def _parse_statement(body: bytes, status: int) -> dict:
    if status != 200:
        raise TransportPinError(
            f"the peer answered {status} for {PIN_PATH} (is it upgraded and "
            "served over https?)"
        )
    if len(body) > _MAX_STATEMENT_BYTES:
        raise TransportPinError("the transport statement is too large")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise TransportPinError("the transport statement is not JSON") from exc


def _unverified_context() -> ssl.SSLContext:
    """TLS that checks no CA chain and no name: the SPKI pin replaces both
    (checked by ``_check_peer`` before any request byte is sent), and the
    statement fetched over it is verified by its signature."""
    context = ssl.create_default_context()  # NOSONAR - pinned by SPKI, see above
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # nosemgrep: sysmanage-unverified-tls -- verified by SPKI pin (_check_peer) instead
    context.check_hostname = False  # NOSONAR - see above
    # nosemgrep: sysmanage-unverified-tls -- verified by SPKI pin (_check_peer) instead
    context.verify_mode = ssl.CERT_NONE  # NOSONAR - see above
    return context


def pins_for(
    url: str, peer_cert_pem: str, peer_identity_pem: Optional[str] = None
) -> List[str]:
    """The TLS keys ``url``'s server may present, from its statement signed
    by ``peer_cert_pem`` (and ``peer_identity_pem``'s ML-DSA key, when the
    statement is PQ-signed; fetched when not cached).  Raises
    TransportPinError."""
    _require_https(url)
    if not peer_cert_pem:
        raise TransportPinError("no federation certificate is pinned for this peer")
    key = _cache_key(url, peer_cert_pem, peer_identity_pem)
    cached = _cached(key)
    if cached is not None:
        return cached
    base = _origin(url)[3]
    try:
        with httpx.Client(
            transport=httpx.HTTPTransport(verify=_unverified_context()),
            timeout=_FETCH_TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as client, client.stream("GET", base + PIN_PATH) as response:
            body = b""
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > _MAX_STATEMENT_BYTES:
                    break
            status = response.status_code
    except httpx.HTTPError as exc:
        raise TransportPinError(
            f"the transport statement could not be fetched: {exc}"
        ) from exc
    spki, expires = verify_statement(
        _parse_statement(body, status),
        peer_cert_pem,
        peer_identity_pem=peer_identity_pem,
    )
    _remember(key, spki, expires)
    return spki


async def pins_for_async(
    url: str, peer_cert_pem: str, peer_identity_pem: Optional[str] = None
) -> List[str]:
    """``pins_for`` for async callers."""
    _require_https(url)
    if not peer_cert_pem:
        raise TransportPinError("no federation certificate is pinned for this peer")
    key = _cache_key(url, peer_cert_pem, peer_identity_pem)
    cached = _cached(key)
    if cached is not None:
        return cached
    base = _origin(url)[3]
    try:
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(verify=_unverified_context()),
            timeout=_FETCH_TIMEOUT_SECONDS,
            follow_redirects=False,
        ) as client, client.stream("GET", base + PIN_PATH) as response:
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > _MAX_STATEMENT_BYTES:
                    break
            status = response.status_code
    except httpx.HTTPError as exc:
        raise TransportPinError(
            f"the transport statement could not be fetched: {exc}"
        ) from exc
    spki, expires = verify_statement(
        _parse_statement(body, status),
        peer_cert_pem,
        peer_identity_pem=peer_identity_pem,
    )
    _remember(key, spki, expires)
    return spki


# --- the transports -----------------------------------------------------------


def _observed_spki(ssl_object) -> str:
    from backend.security.agent_mtls import spki_sha256  # noqa: PLC0415

    der = ssl_object.getpeercert(True) if ssl_object else None
    if not der:
        return ""
    return spki_sha256(x509.load_der_x509_certificate(der))


def _check_peer(stream, origin: str, pins: Dict[str, List[str]]) -> None:
    """Raise ``httpcore.ConnectError`` unless the TLS peer's key is pinned."""
    allowed = pins.get(origin)
    observed = _observed_spki(stream.get_extra_info("ssl_object"))
    if allowed and observed and observed in allowed:
        return
    logger.warning(
        "Federation connection to %s refused: its TLS key %s is not one the "
        "peer's signed statement names (%s)",
        sanitize_log(origin),
        observed[:16] or "(none)",
        ", ".join(p[:16] for p in allowed or []) or "no statement",
    )
    raise httpcore.ConnectError(
        f"the TLS certificate served by {origin} is not the one this "
        "federation peer pinned"
    )


class _PinnedStream(httpcore.NetworkStream):
    def __init__(self, inner, origin, pins):
        self._inner, self._origin, self._pins = inner, origin, pins

    def read(self, max_bytes, timeout=None):
        return self._inner.read(max_bytes, timeout)

    def write(self, buffer, timeout=None):
        self._inner.write(buffer, timeout)

    def close(self):
        self._inner.close()

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        tls = self._inner.start_tls(ssl_context, server_hostname, timeout)
        try:
            _check_peer(tls, self._origin, self._pins)
        except httpcore.ConnectError:
            tls.close()
            raise
        return tls


class _PinnedAsyncStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner, origin, pins):
        self._inner, self._origin, self._pins = inner, origin, pins

    async def read(self, max_bytes, timeout=None):
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer, timeout=None):
        await self._inner.write(buffer, timeout)

    async def aclose(self):
        await self._inner.aclose()

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        tls = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        try:
            _check_peer(tls, self._origin, self._pins)
        except httpcore.ConnectError:
            await tls.aclose()
            raise
        return tls


class _PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, pins):
        self._inner, self._pins = httpcore.SyncBackend(), pins

    def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        stream = self._inner.connect_tcp(
            host, port, timeout, local_address, socket_options
        )
        return _PinnedStream(stream, f"{str(host).lower()}:{port}", self._pins)

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError(
            "federation peers are not reached over unix sockets"
        )

    def sleep(self, seconds):
        self._inner.sleep(seconds)


class _PinnedAsyncBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, pins):
        self._inner, self._pins = httpcore.AnyIOBackend(), pins

    async def connect_tcp(
        self, host, port, timeout=None, local_address=None, socket_options=None
    ):
        stream = await self._inner.connect_tcp(
            host, port, timeout, local_address, socket_options
        )
        return _PinnedAsyncStream(stream, f"{str(host).lower()}:{port}", self._pins)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError(
            "federation peers are not reached over unix sockets"
        )

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


def _peer_cert(request: httpx.Request) -> str:
    cert = request.extensions.get(PEER_CERT_EXTENSION)
    if not cert:
        raise httpx.ConnectError(
            "federation request has no pinned peer certificate", request=request
        )
    return cert


def _peer_identity(request: httpx.Request) -> Optional[str]:
    return request.extensions.get(PEER_IDENTITY_EXTENSION) or None


def _origin_of(request: httpx.Request) -> str:
    _scheme, host, port, _base = _origin(str(request.url))
    return f"{host}:{port}"


class PinnedTransport(httpx.BaseTransport):
    """An httpx transport that only talks to the TLS key a federation peer
    named in its signed statement (see the module docstring)."""

    def __init__(self, **pool_kwargs):
        self._pins: Dict[str, List[str]] = {}
        self._inner = httpx.HTTPTransport(verify=_unverified_context())
        self._inner._pool = httpcore.ConnectionPool(  # pylint: disable=protected-access
            ssl_context=_unverified_context(),
            network_backend=_PinnedBackend(self._pins),
            **pool_kwargs,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            self._pins[_origin_of(request)] = pins_for(
                str(request.url), _peer_cert(request), _peer_identity(request)
            )
        except TransportPinError as exc:
            logger.warning("Federation connection refused: %s", exc)
            raise httpx.ConnectError(str(exc), request=request) from exc
        try:
            return self._inner.handle_request(request)
        except httpx.ConnectError:
            forget(str(request.url))  # a renewed key is fetched next time
            raise

    def close(self) -> None:
        self._inner.close()


class PinnedAsyncTransport(httpx.AsyncBaseTransport):
    """``PinnedTransport`` for ``httpx.AsyncClient``."""

    def __init__(self, **pool_kwargs):
        self._pins: Dict[str, List[str]] = {}
        self._inner = httpx.AsyncHTTPTransport(verify=_unverified_context())
        self._inner._pool = (
            httpcore.AsyncConnectionPool(  # pylint: disable=protected-access
                ssl_context=_unverified_context(),
                network_backend=_PinnedAsyncBackend(self._pins),
                **pool_kwargs,
            )
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            self._pins[_origin_of(request)] = await pins_for_async(
                str(request.url), _peer_cert(request), _peer_identity(request)
            )
        except TransportPinError as exc:
            logger.warning("Federation connection refused: %s", exc)
            raise httpx.ConnectError(str(exc), request=request) from exc
        try:
            return await self._inner.handle_async_request(request)
        except httpx.ConnectError:
            forget(str(request.url))
            raise

    async def aclose(self) -> None:
        await self._inner.aclose()


def client_kwargs(asynchronous: bool = True) -> dict:
    """httpx client keyword arguments for a federation client: a pinned
    transport where signatures are enforced, nothing (the system CA store,
    as before) on an explicit development box."""
    from backend.config import config as config_module  # noqa: PLC0415

    if not config_module.federation_enforce_cert_pinning():
        return {}
    return {"transport": PinnedAsyncTransport() if asynchronous else PinnedTransport()}


def request_extensions(
    peer_cert_pem: Optional[str], peer_identity_pem: Optional[str] = None
) -> dict:
    """The ``extensions=`` argument that tells the transport which pinned
    certificate the request's peer must hold and, when given, the peer's
    identity key text (its ML-DSA-87 block checks the statement's
    post-quantum signature)."""
    extensions = {PEER_CERT_EXTENSION: peer_cert_pem or ""}
    if peer_identity_pem:
        extensions[PEER_IDENTITY_EXTENSION] = peer_identity_pem
    return extensions
