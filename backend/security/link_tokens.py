# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""One-use emailed link tokens: password reset and invitations (ROADMAP 28.5).

The token in an emailed link is a credential: whoever holds it sets the
account's password.  Before 28.5 it was a UUID stored in clear, so anyone who
could read the database (a backup, a read-only SQL injection) could take over
any account with a reset outstanding.  Now the link carries 256 random bits
and the database keeps only a keyed digest of them: PBKDF2-HMAC-SHA256 with a
key derived from the server's JWT secret (``v2$<hex>``), deterministic so it
can be looked up by index.  A copy of the database alone cannot even test a
guess.  Rows written by 3.16.1.14 hold the plain SHA-256 (64 hex); they are
still accepted until they expire (``LEGACY_ACCEPTED_UNTIL``), and a new link
is always written in the keyed form.

Links carry the token in the URL's fragment (``#token=``), which browsers
never send to a server, so it does not land in a web server's access log;
the console reads the fragment and posts the token in a request body.
Throttles for the public routes that take these tokens are here too: a small
in-process sliding window per client address and per account.
"""

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

_HEX = frozenset("0123456789abcdef")
PREFIX = "v2$"
# The token has 256 random bits, so the work factor adds nothing against a
# guess; it is there because a link token is password-grade data.
ITERATIONS = 100_000
# The longest-lived link is an invitation (7 days): every plain SHA-256 row
# (written by 3.16.1.14 only) has expired by this date.  Remove
# legacy_digest() and lookup_forms()'s second form after it.
LEGACY_ACCEPTED_UNTIL = "2027-01-31"


def _secret() -> str:
    # pylint: disable-next=import-outside-toplevel
    from backend.auth import auth_handler  # noqa: PLC0415

    return str(auth_handler.JWT_SECRET or "")


def _key(secret: Optional[str] = None) -> bytes:
    """The digest key: derived from the JWT secret, never stored."""
    material = (secret if secret is not None else _secret()).encode("utf-8")
    return hmac.new(material, b"sysmanage link token v2", hashlib.sha256).digest()


def new_token() -> Tuple[str, str]:
    """``(plaintext, digest)``: send the plaintext, store the digest."""
    plaintext = secrets.token_urlsafe(32)
    return plaintext, digest(plaintext)


def digest(token: str, secret: Optional[str] = None) -> str:
    """The stored form of a link token: ``v2$`` and its keyed PBKDF2 hex."""
    derived = hashlib.pbkdf2_hmac(
        "sha256", str(token or "").encode("utf-8"), _key(secret), ITERATIONS
    )
    return PREFIX + derived.hex()


def legacy_digest(token: str) -> str:
    """The plain SHA-256 that 3.16.1.14 stored (see LEGACY_ACCEPTED_UNTIL)."""
    # codeql[py/weak-sensitive-data-hashing] the 3.16.1.14 digest of a random link token, read only until LEGACY_ACCEPTED_UNTIL; new ones use keyed PBKDF2
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def lookup_forms(token: str) -> List[str]:
    """Every stored value that matches ``token``: the keyed digest, then the
    legacy SHA-256 of a link written before it."""
    return [digest(token), legacy_digest(token)]


def is_digest(value: str) -> bool:
    """Whether a stored value is a digest (keyed, or the legacy SHA-256)."""
    if isinstance(value, str) and value.startswith(PREFIX):
        value = value[len(PREFIX) :]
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
