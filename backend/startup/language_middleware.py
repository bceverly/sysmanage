# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Request-language middleware: every ``_()`` in a request speaks the
language the user picked in the UI.

The web UI sends its selected language as ``Accept-Language`` on every API
call (frontend/src/Services/api.js).  This middleware turns that header into
one of the locales the server ships (``de-DE`` -> ``de``, ``zh-CN`` ->
``zh_CN``) and makes it the active language for the rest of the request, in
a ContextVar (backend/i18n), so requests in different languages served at
the same time never mix.  A request with no usable header (the agent, curl,
a language the server does not ship) leaves the server's language in force.

Pure ASGI rather than BaseHTTPMiddleware: the value is set before the app
runs and reset after it, in the same context the endpoint (and the thread
pool it may run in) inherits.  WebSocket traffic is the agent's, which is
never translated, so only HTTP is touched.
"""

from backend.i18n import parse_accept_language, reset_language, use_language


def _header(scope, name: bytes):
    for key, value in scope.get("headers") or ():
        if key.lower() == name:
            return value.decode("latin-1")
    return None


class RequestLanguageMiddleware:  # pylint: disable=too-few-public-methods
    """ASGI middleware: binds the request's ``Accept-Language`` locale."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        language = parse_accept_language(_header(scope, b"accept-language"))
        token = use_language(language)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_language(token)
