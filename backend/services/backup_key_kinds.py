# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The two kinds of backup encryption key restate takes.

An OpenPGP key (armored, made by gpg) or a post-quantum key of restate's own
(restate 5.1, ``restate keygen``): ML-KEM-1024 + X448, in a short text file
whose first line names it.  restate tells them apart by that first line, not
by the file's name, and a repository may hold files sealed to both after a
rotation from one to the other (``--decrypt-with`` takes both kinds).

Everything that reads a stored key or a key sent to it -- restore, the
break-glass export, the host card -- asks here instead of looking for an
OpenPGP armor header, so a post-quantum key is never refused as "not a key".
"""

import re
from typing import Any, Optional

OPENPGP = "openpgp"
POST_QUANTUM = "post-quantum"

OPENPGP_SECRET_MARKER = "BEGIN PGP PRIVATE KEY BLOCK"
OPENPGP_PUBLIC_MARKER = "BEGIN PGP PUBLIC KEY BLOCK"
PQ_SECRET_FIRST = "restate-secret-key 1"
PQ_PUBLIC_FIRST = "restate-public-key 1"
PQ_KEM = "ML-KEM-1024+X448"

_ID_LINE = re.compile(r"^id ([0-9A-F]{16})$", re.MULTILINE)


def _first_line(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    return text.lstrip().split("\n", 1)[0].strip()


def is_pq_secret(text: Any) -> bool:
    """A restate post-quantum SECRET key."""
    return _first_line(text) == PQ_SECRET_FIRST


def is_pq_public(text: Any) -> bool:
    """A restate post-quantum PUBLIC key."""
    return _first_line(text) == PQ_PUBLIC_FIRST


def is_secret_key(text: Any) -> bool:
    """A secret backup key of either kind."""
    return is_pq_secret(text) or (
        isinstance(text, str) and OPENPGP_SECRET_MARKER in text
    )


def is_public_key(text: Any) -> bool:
    """A public backup key of either kind (never a secret one)."""
    if is_pq_public(text):
        return True
    return (
        isinstance(text, str)
        and OPENPGP_PUBLIC_MARKER in text
        and "PRIVATE KEY" not in text
    )


def key_kind(text: Any) -> Optional[str]:
    """``post-quantum`` or ``openpgp`` for a key of either half, else None."""
    if is_pq_public(text) or is_pq_secret(text):
        return POST_QUANTUM
    if isinstance(text, str) and (
        OPENPGP_PUBLIC_MARKER in text or OPENPGP_SECRET_MARKER in text
    ):
        return OPENPGP
    return None


def pq_key_id(text: Any) -> Optional[str]:
    """The 16-hex id a post-quantum key names itself by (what restate's
    ``du`` and its errors call it), or None."""
    if key_kind(text) != POST_QUANTUM:
        return None
    found = _ID_LINE.search(text)
    return found.group(1) if found else None


def file_suffix(text: Any) -> str:
    """The file name ending a key of this kind is kept under: ``.sec`` /
    ``.pub`` for a post-quantum key (restate keygen's names), ``.asc`` for
    an armored OpenPGP one."""
    if is_pq_secret(text):
        return ".sec"
    if is_pq_public(text):
        return ".pub"
    return ".asc"
