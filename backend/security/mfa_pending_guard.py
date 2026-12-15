# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Per-challenge guess limit and single use for MFA-pending tokens.

A password login for an MFA user returns a short-lived pending token
(``auth_handler.sign_mfa_pending_token``) carrying a random ``jti``.  The
second-factor endpoint asks this guard before it checks a code:

* each ``jti`` may be used for at most ``MAX_ATTEMPTS`` code checks; after
  that the token is dead and the user has to log in again, and
* a ``jti`` that succeeded is refused afterwards, so one pending token
  mints at most one session, and
* the emailed one-time code can be requested at most
  ``MAX_EMAIL_REQUESTS`` times per ``jti``, no more often than once every
  ``EMAIL_COOLDOWN_SECONDS`` per ``jti`` and per account, so someone who
  has the password cannot flood the user's inbox
  (``begin_email_request``).

An attempt is reserved BEFORE the code is checked (``begin_attempt``), so
firing many requests in parallel with one token cannot get more than
``MAX_ATTEMPTS`` guesses through.

The state is in-process, like the per-IP counters in ``login_security``:
the server has no shared store for short-lived security state, and in
multi-worker mode a token's requests can land on different workers.  The
hard limit that holds across workers is the per-account lockout, which is
in the database (``login_security.record_failed_login_for_user``): every
wrong code counts toward it exactly like a wrong password.
"""

import threading
import time
from dataclasses import dataclass
from typing import Dict

# Wrong codes allowed per pending token before it is dead.
MAX_ATTEMPTS = 5

# Emailed codes allowed per pending token, and the wait between two of them
# (per pending token and per account, so logging in again to get a fresh
# pending token does not reset the wait).
MAX_EMAIL_REQUESTS = 3
EMAIL_COOLDOWN_SECONDS = 60

# begin_email_request() answers.
EMAIL_OK = "ok"
EMAIL_SPENT = "spent"  # the token logged in or used up its code checks
EMAIL_TOO_SOON = "too_soon"
EMAIL_TOO_MANY = "too_many"


@dataclass
class _Challenge:
    attempts: int
    used: bool
    expires_at: float
    email_requests: int = 0
    last_email_at: float = 0.0


class MfaPendingGuard:
    """Tracks attempts and use per pending-token ``jti`` (thread-safe)."""

    def __init__(self, max_attempts: int = MAX_ATTEMPTS):
        self.max_attempts = max_attempts
        self._lock = threading.Lock()
        self._challenges: Dict[str, _Challenge] = {}
        # Account -> time of its last emailed code.
        self._last_email_by_user: Dict[str, float] = {}

    def _challenge(self, jti: str, expires_at: float) -> _Challenge:
        """The state for ``jti``, created on first sight (lock held)."""
        challenge = self._challenges.get(jti)
        if challenge is None:
            challenge = _Challenge(attempts=0, used=False, expires_at=expires_at)
            self._challenges[jti] = challenge
        return challenge

    def begin_attempt(self, jti: str, expires_at: float) -> bool:
        """Reserve one code check for ``jti``.

        Returns False when the token already succeeded or has used up its
        attempts; the caller must refuse the request without checking the
        code.
        """
        now = time.time()
        with self._lock:
            self._purge(now)
            challenge = self._challenge(jti, expires_at)
            if challenge.used or challenge.attempts >= self.max_attempts:
                return False
            challenge.attempts += 1
            return True

    def begin_email_request(self, jti: str, userid: str, expires_at: float) -> str:
        """Reserve one emailed code for ``jti`` (the account ``userid``).

        Returns ``EMAIL_OK`` when a code may be sent (and counts it),
        ``EMAIL_SPENT`` when the token already logged in or used up its
        code checks, ``EMAIL_TOO_MANY`` when the token has had its
        ``MAX_EMAIL_REQUESTS`` codes, and ``EMAIL_TOO_SOON`` when the last
        code for this token or this account went out less than
        ``EMAIL_COOLDOWN_SECONDS`` ago.
        """
        now = time.time()
        with self._lock:
            self._purge(now)
            challenge = self._challenge(jti, expires_at)
            if challenge.used or challenge.attempts >= self.max_attempts:
                return EMAIL_SPENT
            if challenge.email_requests >= MAX_EMAIL_REQUESTS:
                return EMAIL_TOO_MANY
            last = max(challenge.last_email_at, self._last_email_by_user.get(userid, 0))
            if now - last < EMAIL_COOLDOWN_SECONDS:
                return EMAIL_TOO_SOON
            challenge.email_requests += 1
            challenge.last_email_at = now
            self._last_email_by_user[userid] = now
            return EMAIL_OK

    def mark_used(self, jti: str) -> bool:
        """Mark ``jti`` as spent after a correct code.

        Returns False if another request already spent it (two correct
        codes racing on one token): only the first one may log in.
        """
        with self._lock:
            challenge = self._challenges.get(jti)
            if challenge is None or challenge.used:
                return False
            challenge.used = True
            return True

    def reset(self) -> None:
        """Forget every challenge (tests)."""
        with self._lock:
            self._challenges.clear()
            self._last_email_by_user.clear()

    def _purge(self, now: float) -> None:
        """Drop challenges whose token has expired: the token itself is
        refused by then, so their state is no longer needed."""
        expired = [jti for jti, c in self._challenges.items() if c.expires_at < now]
        for jti in expired:
            del self._challenges[jti]
        quiet = [
            userid
            for userid, sent_at in self._last_email_by_user.items()
            if now - sent_at >= EMAIL_COOLDOWN_SECONDS
        ]
        for userid in quiet:
            del self._last_email_by_user[userid]


mfa_pending_guard = MfaPendingGuard()
