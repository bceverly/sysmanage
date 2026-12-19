# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The rate-hold middleware answers a RateHeld (also inside an exception
group) and lets everything else through: a cancellation or an interrupt is
never swallowed, even beside a RateHeld in one group (2026-12-18)."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from backend.services.fleet_rate_hold import RateHeld
from backend.startup import fleet_rate_middleware as mw

SCOPE = {
    "type": "http",
    "method": "POST",
    "path": "/api/v1/host/h1/reboot",
    "headers": [(b"authorization", b"Bearer alice")],
}


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


async def _send(_message):
    return None


def _run(error):
    async def app(_scope, _receive_fn, _send_fn):
        raise error

    middleware = mw.FleetRateMiddleware(app)
    held = AsyncMock()
    with patch.object(mw.FleetRateMiddleware, "_held", held):
        asyncio.run(middleware(dict(SCOPE), _receive, _send))
    return held


@pytest.mark.parametrize(
    "error",
    [
        RateHeld(7),
        BaseExceptionGroup(
            "g", [ValueError("x"), BaseExceptionGroup("h", [RateHeld(7)])]
        ),
        BaseExceptionGroup("g", [RateHeld(7)]),
    ],
)
def test_a_rate_held_request_is_answered(error):
    held = _run(error)
    assert held.await_count == 1 and held.await_args.args[2] == 7


@pytest.mark.parametrize(
    "error,expected",
    [
        (asyncio.CancelledError(), asyncio.CancelledError),
        (KeyboardInterrupt(), KeyboardInterrupt),
        (ValueError("route bug"), ValueError),
        (
            BaseExceptionGroup("g", [RateHeld(7), asyncio.CancelledError()]),
            BaseExceptionGroup,
        ),
        (ExceptionGroup("g", [ValueError("x")]), ExceptionGroup),
    ],
)
def test_anything_else_propagates(error, expected):
    async def app(_scope, _receive_fn, _send_fn):
        raise error

    middleware = mw.FleetRateMiddleware(app)
    held = AsyncMock()
    with patch.object(mw.FleetRateMiddleware, "_held", held):
        with pytest.raises(expected):
            asyncio.run(middleware(dict(SCOPE), _receive, _send))
    assert held.await_count == 0


def test_the_helper_finds_nothing_in_a_plain_exception():
    assert mw._held_from(ValueError("x")) is None  # pylint: disable=protected-access
