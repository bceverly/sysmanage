# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Bind each signed-in change request for the rate-based hold of four-eyes
for fleet-wide power (``services/fleet_rate_hold``, ROADMAP 28.5).

Pure ASGI, the innermost middleware: the route's ``RateHeld`` reaches it
directly (no task group in between to wrap it), and the active tenant is
already bound by ``ActiveTenantMiddleware`` outside it.  It keeps the
request body (JSON up to 1 MiB) so a held request can be replayed exactly
when approved; a request it cannot keep is refused when held instead.
"""

import json
from typing import Optional

from backend.i18n import _
from backend.services import fleet_rate_hold

_CHANGES = {"POST", "PUT", "PATCH", "DELETE"}


def _header(scope, name: bytes) -> Optional[str]:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _keepable(scope) -> bool:
    kind = (_header(scope, b"content-type") or "").lower()
    length = _header(scope, b"content-length")
    if length and length.isdigit() and int(length) > fleet_rate_hold.MAX_BODY:
        return False
    return not kind or kind.startswith("application/json")


async def _read_body(receive) -> bytes:
    chunks, more = [], True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunks.append(message.get("body", b""))
        more = message.get("more_body", False)
    return b"".join(chunks)


async def _kept_body(scope, receive):
    """``(body, receive)``: the request body kept for a possible hold, and a
    receive that hands the app the same body; ``(None, receive)`` when the
    request is not JSON."""
    if not _keepable(scope):
        return None, receive
    body = await _read_body(receive)
    replayed = False

    async def receive_kept():
        nonlocal replayed
        if not replayed:
            replayed = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return body, receive_kept


def _held_from(error: BaseException) -> Optional[fleet_rate_hold.RateHeld]:
    """The RateHeld raised by the route, also inside an exception group.
    None when the group also holds a cancellation or an interrupt (anything
    that is not an Exception): that goes on up rather than be answered."""
    if isinstance(error, fleet_rate_hold.RateHeld):
        return error
    if not isinstance(error, BaseExceptionGroup):
        return None
    found = None
    for inner in error.exceptions:
        held = _held_from(inner)
        if held is not None:
            found = found or held
        elif not isinstance(inner, Exception):
            return None
    return found


async def _answer(send, status: int, body: dict) -> None:
    payload = json.dumps(body).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
                (fleet_rate_hold.HELD_HEADER.lower().encode("ascii"), b"1"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": payload})


class FleetRateMiddleware:
    """See the module docstring."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        authorization = _header(scope, b"authorization") or ""
        if (
            scope.get("type") != "http"
            or scope.get("method") not in _CHANGES
            or not authorization.startswith("Bearer ")
        ):
            await self.app(scope, receive, send)
            return
        body, downstream = await _kept_body(scope, receive)
        ctx = fleet_rate_hold.RequestContext(
            method=scope["method"],
            path=scope.get("path", ""),
            query=(scope.get("query_string") or b"").decode("latin-1"),
            # Too big to keep: refused rather than held.
            body=(
                body if body is None or len(body) <= fleet_rate_hold.MAX_BODY else None
            ),
            authorization=authorization,
            approved=fleet_rate_hold.take_nonce(
                _header(scope, fleet_rate_hold.APPROVED_HEADER.encode("ascii"))
            ),
        )

        async def send_marked(message):
            if message.get("type") == "http.response.start":
                ctx.responded = True
            await send(message)

        token = fleet_rate_hold.bind(ctx)
        try:
            await self.app(scope, downstream, send_marked)
        # RateHeld is a BaseException (a route's broad ``except Exception``
        # must not swallow it), so it is caught by name, and inside a task
        # group's exception group; a cancellation or an interrupt propagates.
        except (fleet_rate_hold.RateHeld, BaseExceptionGroup) as error:
            held = _held_from(error)
            if held is None or ctx.responded:
                raise
            await self._held(send, ctx, held.hosts, held.whole)
        finally:
            fleet_rate_hold.unbind(token)

    @staticmethod
    async def _held(send, ctx, hosts: int, whole: bool) -> None:
        if ctx.body is None:
            await _answer(
                send,
                429,
                {
                    "detail": _(
                        "You have sent commands to too many hosts one at a time; "
                        "this request cannot wait for approval, so it was refused"
                    )
                },
            )
            return
        from starlette.concurrency import (  # pylint: disable=import-outside-toplevel
            run_in_threadpool,
        )

        answer = await run_in_threadpool(fleet_rate_hold.store_held, ctx, hosts, whole)
        await _answer(send, 202, answer)
