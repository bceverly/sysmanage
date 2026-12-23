# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Headers only nginx may set, believed only from nginx (2026-12-22).

The outermost middleware.  On every HTTP request and WebSocket handshake it
checks nginx's proxy secret (``backend/security/proxy_auth.py``) and rewrites
the request before anything reads it:

  * the secret header is removed;
  * without the secret, ``X-SSL-Client-Cert`` is removed: the request is
    treated as presenting no client certificate;
  * when the address headers are believed (proxy_auth.addresses_believed)
    and the peer is a trusted proxy (``security.trusted_proxies``), the
    client address becomes the right-most ``X-Forwarded-For`` hop that is not
    a trusted proxy and the scheme comes from ``X-Forwarded-Proto``; when
    they are not believed, ``X-Forwarded-For``, ``X-Real-IP`` and
    ``X-Forwarded-Proto`` are removed, so every later reader sees the peer.

uvicorn's own proxy-header handling is turned off (``proxy_headers=False``
in backend/main.py): it believed those headers from any loopback process.
The verdict is left in ``scope["sysmanage.proxy_auth"]`` for the Settings
card.
"""

from backend.security import proxy_auth
from backend.security.client_address import (
    _is_trusted,
    client_address,
    trusted_proxies,
)

SCOPE_KEY = "sysmanage.proxy_auth"

_SECRET = proxy_auth.HEADER.encode("latin-1")
_CERT = b"x-ssl-client-cert"
_FORWARDED_FOR = b"x-forwarded-for"
_FORWARDED_PROTO = b"x-forwarded-proto"
_ADDRESS_HEADERS = frozenset({_FORWARDED_FOR, b"x-real-ip", _FORWARDED_PROTO})
_SCHEMES = {"http", "https", "ws", "wss"}


def _scheme(scope, headers) -> None:
    """The scheme nginx saw (X-Forwarded-Proto), when it is one we know."""
    for name, value in headers:
        if name != _FORWARDED_PROTO:
            continue
        proto = value.decode("latin-1").strip().lower()
        if proto in _SCHEMES:
            if scope["type"] == "websocket":
                proto = proto.replace("http", "ws")
            scope["scheme"] = proto
        return


def _apply_addresses(scope, headers) -> None:
    """What uvicorn's ProxyHeadersMiddleware did, from a believed proxy."""
    client = scope.get("client")
    peer = client[0] if client else None
    networks = trusted_proxies()
    if peer is None or not _is_trusted(peer, networks):
        return
    forwarded = [
        value.decode("latin-1") for name, value in headers if name == _FORWARDED_FOR
    ]
    if forwarded:
        address = client_address(peer, ", ".join(forwarded), networks)
        if address and address != peer:
            scope["client"] = (address, 0)
    _scheme(scope, headers)


def _rewrite(scope) -> None:
    headers = list(scope.get("headers") or [])
    presented = [value for name, value in headers if name == _SECRET]
    verdict = proxy_auth.check(presented)
    scope[SCOPE_KEY] = verdict
    kept = [(name, value) for name, value in headers if name != _SECRET]
    refused = False
    if verdict != proxy_auth.VERIFIED:
        if any(name == _CERT for name, _value in kept):
            kept = [(name, value) for name, value in kept if name != _CERT]
            refused = True
    if proxy_auth.addresses_believed(verdict):
        _apply_addresses(scope, kept)
    elif any(name in _ADDRESS_HEADERS for name, _value in kept):
        kept = [(name, value) for name, value in kept if name not in _ADDRESS_HEADERS]
        refused = True
    if refused:
        proxy_auth.note_refused(verdict)
    scope["headers"] = kept


class ProxyAuthMiddleware:
    """Checks nginx's proxy secret before anything reads nginx's headers."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            scope = dict(scope)
            _rewrite(scope)
        await self.app(scope, receive, send)
