# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""High-entropy credentials kept as a SHA-256 digest (ROADMAP 28.5).

For a secret the server only ever COMPARES -- the agent's host token, a
registration key, a child host's auto-approve token -- the database keeps
``sha256$<hex>`` instead of the value.  Each of these carries at least 122
random bits, so the digest cannot be reversed by guessing and needs no key
(rotating the server's own secrets must never lock agents out).

A row written before this release holds the value in clear: it is matched as
it is (``lookup_forms`` / ``matches``) until the migration (q166secretsdigest)
rewrites it.  A presented value shaped like a digest is never compared with
a stored value directly, so the stored form itself is never a credential.
"""

import hashlib
import hmac
from typing import List, Optional

PREFIX = "sha256$"


def digest(token: str) -> str:
    """The stored form of a credential."""
    return PREFIX + hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def is_digest(stored: Optional[str]) -> bool:
    return isinstance(stored, str) and stored.startswith(PREFIX)


def matches(presented, stored) -> bool:
    """Is ``presented`` the value whose stored form is ``stored``?  A stored
    digest is never accepted as the value itself."""
    if not presented or not stored:
        return False
    presented = str(presented)
    if is_digest(stored):
        expected, given = str(stored), digest(presented)
    elif is_digest(presented):
        return False
    else:
        expected, given = str(stored), presented
    return hmac.compare_digest(expected.encode(), given.encode())


def lookup_forms(presented) -> List[str]:
    """The stored values that match ``presented``: its digest, and (for a row
    from before this release) the value itself, unless what was presented is
    shaped like a digest."""
    if not presented:
        return []
    presented = str(presented)
    forms = [digest(presented)]
    if not is_digest(presented):
        forms.append(presented)
    return forms


def fingerprint(token) -> str:
    """A short, one-way label of a presented value, for logs and audits."""
    if not token:
        return ""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()[:12]
