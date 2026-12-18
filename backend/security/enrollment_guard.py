# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Rate limit on failed enrollment credentials (ROADMAP 28.4, Enrollment).

``POST /host/register`` needs no login: it is how a new agent introduces
itself.  An enrollment token or registration key in it is checked against
the database, so without a limit anyone could ask about as many guesses as
they liked.  The secrets are 256-bit random values, so guessing one is not a
realistic attack -- this is defense in depth, and it keeps a client that
hammers the endpoint with bad credentials from costing a database lookup each
time.

Only FAILURES count, per client address (``X-Forwarded-For`` believed only
from a trusted proxy, see client_address): a fleet enrolling with a valid
token is never slowed, however many hosts it brings at once.  Once an address
has had ``MAX_FAILURES`` refusals in ``WINDOW_SECONDS``, its further attempts
that carry a credential are answered 429 with Retry-After until the window
passes.  The count is per server worker (in memory), so a server with N
workers allows up to N times as many.
"""

import threading
import time
from typing import Dict, Optional, Tuple

from fastapi import HTTPException

from backend.i18n import _
from backend.utils.verbosity_logger import get_logger, sanitize_log

logger = get_logger("backend.security.enrollment_guard")

MAX_FAILURES = 30
WINDOW_SECONDS = 600
# Bound on distinct addresses tracked; stale ones are dropped past it.
_PURGE_AT = 10_000

_lock = threading.Lock()
# address -> (window start, failures)
_failures: Dict[str, Tuple[float, int]] = {}


def _address(request) -> str:
    if request is None:
        return "unknown"
    from backend.security.client_address import (  # noqa: PLC0415
        request_client_address,
    )

    try:
        return request_client_address(request)
    except Exception:  # pylint: disable=broad-exception-caught
        return "unknown"


def _current(address: str, now: float) -> Tuple[float, int]:
    start, count = _failures.get(address, (now, 0))
    if now - start >= WINDOW_SECONDS:
        return now, 0
    return start, count


def check(request, has_credential: bool, now: Optional[float] = None) -> None:
    """429 when this address is over its failure budget and the request
    carries a credential to check.  Registration without one (a host that
    waits for approval) is not limited here."""
    if not has_credential:
        return
    now = time.monotonic() if now is None else now
    address = _address(request)
    with _lock:
        start, count = _current(address, now)
    if count < MAX_FAILURES:
        return
    retry_after = max(1, int(WINDOW_SECONDS - (now - start)))
    raise HTTPException(
        status_code=429,
        detail=_("Too many failed enrollment attempts. Please retry later."),
        headers={"Retry-After": str(retry_after)},
    )


def record_failure(request, now: Optional[float] = None) -> None:
    """Count one refused credential for this request's address."""
    now = time.monotonic() if now is None else now
    address = _address(request)
    with _lock:
        start, count = _current(address, now)
        _failures[address] = (start, count + 1)
        if len(_failures) > _PURGE_AT:
            for key in [
                k for k, (s, _c) in _failures.items() if now - s >= WINDOW_SECONDS
            ]:
                _failures.pop(key, None)
    if count + 1 == MAX_FAILURES:
        logger.warning(
            "Enrollment: %s refused credentials %d times in %d s; further "
            "attempts from it are refused until the window passes",
            sanitize_log(address),
            MAX_FAILURES,
            WINDOW_SECONDS,
        )


def reset_for_tests() -> None:
    with _lock:
        _failures.clear()
