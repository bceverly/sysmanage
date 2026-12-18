# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One-use emailed link tokens: password reset and invitations (ROADMAP 28.5).

The token in an emailed link is a credential: whoever holds it sets the
account's password.  Before 28.5 it was a UUID stored in clear, so anyone who
could read the database (a backup, a read-only SQL injection) could take over
any account with a reset outstanding.  Now the link carries 256 random bits
and the database keeps only their SHA-256 (the same reasoning as API keys: a
random secret with full entropy needs no slow hash, and a fast one can be
looked up by index).

Links carry the token in the URL's fragment (``#token=``), which browsers
never send to a server, so it does not land in a web server's access log;
the console reads the fragment and posts the token in a request body.
Throttles for the public routes that take these tokens are here too: a small
in-process sliding window per client address and per account.
"""

import hashlib
import secrets
import threading
import time
from collections import deque
from typing import Deque, Dict, Tuple

_HEX = frozenset("0123456789abcdef")


def new_token() -> Tuple[str, str]:
    """``(plaintext, digest)``: send the plaintext, store the digest."""
    plaintext = secrets.token_urlsafe(32)
    return plaintext, digest(plaintext)


def digest(token: str) -> str:
    """The stored form of a link token (SHA-256 hex)."""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def is_digest(value: str) -> bool:
    """Whether a stored value is already a digest (used by the migration)."""
    return isinstance(value, str) and len(value) == 64 and set(value.lower()) <= _HEX


class SlidingWindow:
    """At most ``limit`` events per ``window`` seconds per key."""

    def __init__(self, limit: int, window: float):
        self.limit = limit
        self.window = window
        self._events: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        """Count one event for ``key``; False (and not counted) when over."""
        now = time.monotonic()
        with self._lock:
            if len(self._events) > 10000:
                self._events.clear()
            events = self._events.setdefault(str(key), deque())
            while events and events[0] < now - self.window:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True

    def reset(self) -> None:
        """Forget everything (tests)."""
        with self._lock:
            self._events.clear()


# Forgot-password requests: per client address and per address asked about
# (the second stops mail-bombing one person from many addresses).
FORGOT_PER_CLIENT = SlidingWindow(limit=10, window=15 * 60)
FORGOT_PER_ACCOUNT = SlidingWindow(limit=3, window=60 * 60)
# Attempts to use or check a link token, per client address.
TOKEN_CHECKS_PER_CLIENT = SlidingWindow(limit=30, window=15 * 60)


def reset_all() -> None:
    """Forget every throttle (tests)."""
    for window in (FORGOT_PER_CLIENT, FORGOT_PER_ACCOUNT, TOKEN_CHECKS_PER_CLIENT):
        window.reset()
