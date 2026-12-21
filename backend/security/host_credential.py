# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The agent's host token, kept as a digest (ROADMAP 28.5).

The host token is the agent's credential (Phase 22.0, agent_identity): whoever
holds it speaks for the host, receives its commands and polls its queue.  It
was stored in clear in ``host.host_token``, so anyone who could read the
database (a dump, a backup, a replica, a read-only SQL injection) could act as
every host.  Now the column holds ``sha256$<hex>`` of the token.

The token carries 186 random bits (a UUID4 plus 64 more), so a plain SHA-256
cannot be reversed by guessing, and it is not keyed: rotating the server's JWT
secret must never lock every agent out.

The plaintext exists only in the request that mints it, and goes only to the
agent that request answers (``issue`` keeps it on the host object for that
request; ``deliverable`` hands it to the reply).  A later reply has nothing
to send, which is what agents since 22.0 expect: they keep the token they
hold when a reply carries none.  A row written before this release still
holds the token in clear; it is matched as it is, and the migration
(q166secretsdigest) rewrites it as a digest.
"""

from typing import Optional

from backend.persistence.models import generate_secure_host_token
from backend.security.secret_digest import (  # noqa: F401 -- re-exported
    PREFIX,
    digest,
    fingerprint,
    is_digest,
    lookup_forms,
    matches,
)

__all__ = [
    "PREFIX",
    "deliverable",
    "digest",
    "fingerprint",
    "is_digest",
    "issue",
    "lookup_forms",
    "matches",
]

# Where ``issue`` leaves the plaintext for the reply of the same request.
_ISSUED = "_sysmanage_issued_host_token"


def issue(host) -> str:
    """Mint a new token for ``host``: store its digest, keep the plaintext on
    the object for this request's reply, and return it."""
    token = generate_secure_host_token()
    host.host_token = digest(token)
    setattr(host, _ISSUED, token)
    return token


def deliverable(host) -> Optional[str]:
    """The token a reply may carry: the one minted in this request, or the
    clear value of a row from before this release; otherwise None."""
    token = getattr(host, _ISSUED, None)
    if token:
        return token
    stored = getattr(host, "host_token", None)
    if stored and not is_digest(stored):
        return stored
    return None
