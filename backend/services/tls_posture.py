# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts talk to the server with post-quantum key exchange (28.18).

Traffic recorded today can be decrypted once a large quantum computer exists
("harvest now, decrypt later"), unless its key exchange was post-quantum.
Before SysManage can require the hybrid group X25519MLKEM768 on the agent
connection, it has to know which hosts would be refused: this is that list.

nginx knows what each connection negotiated (``$ssl_curve``); the package
puts it in a response header on every connection (the agent-mtls include,
rewritten on upgrade), and the agent relays it in its heartbeat with the
name of its own TLS library.  Only nginx's word counts: an agent cannot
claim post-quantum by naming a capable library.
"""

from typing import Optional

# TLS 1.3 hybrid groups (IANA codepoints 0x11EB-0x11ED).  nginx prints the
# name where its OpenSSL can, and the codepoint in hex where it cannot.
_HYBRID_CODEPOINTS = {"0x11eb", "0x11ec", "0x11ed"}

POST_QUANTUM = "post_quantum"
CLASSICAL = "classical"
UNKNOWN = "unknown"
CHANNEL_AUTHENTICATED = "authenticated"
CHANNEL_NONE = "none"


def _clean(value, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] or None


def note(host, report) -> None:
    """Store the heartbeat's ``tls`` report; anything malformed is ignored.

    An agent that does not send one (older than this) leaves the last
    report in place rather than wiping it."""
    if not isinstance(report, dict):
        return
    host.tls_group = _clean(report.get("group"), 64)
    host.tls_library = _clean(report.get("library"), 128)


def note_channel(host, connection) -> None:
    """Record whether the live connection runs the post-quantum channel
    (28.23).  The server KNOWS this -- it ran the handshake -- so nothing the
    agent says is used.  A queued (mock) connection says nothing."""
    value = getattr(connection, "pq_channel", None)
    if isinstance(value, bool):
        host.pq_channel = CHANNEL_AUTHENTICATED if value else CHANNEL_NONE


def is_post_quantum(group: Optional[str]) -> bool:
    """A hybrid ML-KEM group, by name or by codepoint."""
    if not group:
        return False
    value = group.strip().lower()
    return "mlkem" in value or value in _HYBRID_CODEPOINTS


def status(host) -> str:
    """``post_quantum``, ``classical``, or ``unknown`` (the agent is too old
    to report, or the server's nginx cannot say -- it needs 1.21.5)."""
    group = getattr(host, "tls_group", None)
    if not group:
        return UNKNOWN
    return POST_QUANTUM if is_post_quantum(group) else CLASSICAL


def fields(host) -> dict:
    """The hosts list's columns."""
    return {
        "tls_status": status(host),
        "tls_group": getattr(host, "tls_group", None),
        "tls_library": getattr(host, "tls_library", None),
        "pq_channel": getattr(host, "pq_channel", None),
    }
