# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's command-signing keys (ROADMAP 28.4; protocol: signed_command).

WHERE THEY LIVE (decided 2026-12-10)
------------------------------------
One file, ``server-command-keys.json`` (mode 0600), beside the ML-DSA
identity key and the sealed-poll keys in the certificates directory -- the
keys agents trust all live together, so whatever backs up one backs up all.
Not in OpenBAO: every queued command is signed, and the queue must keep
working while OpenBAO is sealed or unreachable (the same reason the identity
key and the poll keys are files).

PER INSTALLATION, NOT PER TENANT (decided 2026-12-10)
-----------------------------------------------------
Agents of every tenant already trust the one identity key of the server they
connect to.  A per-tenant command key would add no protection: whoever holds
the server holds every tenant's key too.  What keeps tenants (and hosts)
apart is that each signature names the host it was queued for, and an agent
refuses a message signed for any other host.

ROTATION AND RECOVERY
---------------------
``rotate()`` adds a new key pair that takes over ANNOUNCE_AHEAD_SECONDS
later: agents fetch the command-keys document with the sealed-poll key at
least daily, so every connected agent knows the new key before the first
message signed with it.  The old key stays announced until every message it
signed has expired.  ``replace()`` is for a lost or stolen key: a new key
signs from now on, and the old ones are dropped from the document at once,
so messages they signed are refused.  Agents learn the new key with their
next sealed-poll key (they ask early when a message names a key they do not
know).  Neither needs the agents to be touched: the document is signed by the
identity key they pin.  Losing the identity key itself is the existing
deliberate re-pin (sysmanage-docs, trust and keys).

    python -m backend.security.command_keys --rotate
    python -m backend.security.command_keys --replace
"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from datetime import timezone
from typing import Any, Dict, List, Optional

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.security import pq_channel, signed_command
from backend.security.certificate_manager import certificate_manager
from backend.security.poll_keys import _release_lock, _take_lock
from backend.i18n import _
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.command_keys")

KEY_FILE = "server-command-keys.json"
DEFAULT_HELD_HOURS = 168
# Beyond the longest a message may wait on purpose, for a send that starts
# just before the queue gives up.
VALIDITY_MARGIN_SECONDS = 3600
_FILE_VERSION = 1

_cache_lock = threading.Lock()
_cache: Dict[str, Any] = {"mtime": None, "pairs": []}
_warned = {"unsigned": False}


@dataclass
class KeyPair:
    """One command-signing key pair and when it is used."""

    ed25519: Any
    mldsa: Any
    active_from: int
    retired_at: Optional[int] = None

    @property
    def public(self) -> signed_command.CommandKey:
        ed_public = self.ed25519.public_key().public_bytes_raw()
        mldsa_public = self.mldsa.public_key().public_bytes_raw()
        return signed_command.CommandKey(
            signed_command.key_id(ed_public, mldsa_public),
            ed_public,
            mldsa_public,
            self.active_from,
        )

    def to_record(self) -> Dict[str, Any]:
        b64e = signed_command._b64e  # pylint: disable=protected-access
        return {
            "ed25519": b64e(self.ed25519.private_bytes_raw()),
            "mldsa_seed": b64e(self.mldsa.private_bytes_raw()),
            "active_from": self.active_from,
            "retired_at": self.retired_at,
        }

    @classmethod
    def from_record(cls, record: Dict[str, Any]) -> "KeyPair":
        mldsa = pq_channel.modules()[1].MLDSA87PrivateKey
        return cls(
            Ed25519PrivateKey.from_private_bytes(base64.b64decode(record["ed25519"])),
            mldsa.from_seed_bytes(base64.b64decode(record["mldsa_seed"])),
            int(record["active_from"]),
            record.get("retired_at"),
        )

    @classmethod
    def generate(cls, active_from: int) -> "KeyPair":
        mldsa = pq_channel.modules()[1].MLDSA87PrivateKey
        return cls(Ed25519PrivateKey.generate(), mldsa.generate(), int(active_from))


def key_path():
    return certificate_manager.cert_dir / KEY_FILE


def _read(path) -> List[KeyPair]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        logger.error("Command key file %s is unreadable: %s", path, error)
        return []
    pairs = []
    for record in data.get("keys", []) if isinstance(data, dict) else []:
        try:
            pairs.append(KeyPair.from_record(record))
        except (KeyError, TypeError, ValueError) as error:
            logger.error("Skipping an unusable command key in %s: %s", path, error)
    return pairs


def _write(path, pairs: List[KeyPair]) -> None:
    body = json.dumps(
        {"v": _FILE_VERSION, "keys": [pair.to_record() for pair in pairs]}
    )
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.replace(tmp, path)


def _pairs() -> List[KeyPair]:
    path = key_path()
    try:
        mtime: Optional[float] = path.stat().st_mtime
    except FileNotFoundError:
        mtime = None
    with _cache_lock:
        if mtime != _cache["mtime"]:
            _cache["pairs"] = _read(path) if mtime is not None else []
            _cache["mtime"] = mtime
        return list(_cache["pairs"])


def _update(change) -> List[KeyPair]:
    """Apply ``change(pairs, now) -> pairs`` to the file under its lock."""
    path = key_path()
    for _attempt in range(50):
        if _take_lock(path):
            break
        time.sleep(0.1)
    else:
        raise OSError(f"{path} is locked by another worker")
    try:
        pairs = change(_read(path), int(time.time()))
        _write(path, pairs)
        return pairs
    finally:
        _release_lock(path)


def supported() -> bool:
    return pq_channel.modules() is not None


def _in_use(pair: KeyPair, now: int) -> bool:
    """Whether ``pair`` signs at ``now``: started, and not yet handed over."""
    return pair.active_from <= now and (
        pair.retired_at is None or pair.retired_at > now
    )


def _signing_pair(now: int) -> Optional[KeyPair]:
    pairs = [p for p in _pairs() if _in_use(p, now)]
    if not pairs:
        _created.clear()
        pairs = [p for p in _update(_first_key) if _in_use(p, now)]
        if _created:
            # The first keys ever: sign what was queued before them, once.
            from backend.security import queued_before_keys  # noqa: PLC0415

            queued_before_keys.start()
    return max(pairs, key=lambda p: p.active_from, default=None)


_created: List[bool] = []  # set by _first_key when it made the first keys


def _first_key(pairs: List[KeyPair], now: int) -> List[KeyPair]:
    if any(_in_use(p, now) for p in pairs):
        return pairs  # another worker created it meanwhile
    logger.info("Creating this server's command-signing keys")
    if not pairs:
        _created.append(True)
    return pairs + [KeyPair.generate(now)]


def rotate(now: Optional[int] = None) -> KeyPair:
    """A new key pair, used from ANNOUNCE_AHEAD_SECONDS on."""
    start = (now or int(time.time())) + signed_command.ANNOUNCE_AHEAD_SECONDS
    new = KeyPair.generate(start)

    def change(pairs, now_):
        # Keys whose last messages have all expired are gone for good.
        gone = now_ - signed_command.MAX_VALIDITY_SECONDS
        pairs = [p for p in pairs if p.retired_at is None or p.retired_at > gone]
        for pair in pairs:
            if pair.retired_at is None:
                pair.retired_at = start
        return pairs + [new]

    _update(change)
    return new


def replace() -> KeyPair:
    """A new key pair, used now; every older one is withdrawn at once."""
    holder: Dict[str, KeyPair] = {}

    def change(_pairs, now):
        holder["new"] = KeyPair.generate(now)
        return [holder["new"]]

    _update(change)
    return holder["new"]


def published(now: Optional[int] = None) -> List[signed_command.CommandKey]:
    """The keys an agent may meet: current, upcoming, and retired ones whose
    messages can still be valid."""
    current = now or int(time.time())
    keep_after = current - signed_command.MAX_VALIDITY_SECONDS
    return [
        pair.public
        for pair in _pairs()
        if pair.retired_at is None or pair.retired_at > keep_after
    ]


def announcement(identity_key, now: Optional[int] = None) -> Optional[dict]:
    """The command-keys document, or None when there is nothing to announce."""
    current = now or int(time.time())
    if not supported() or _signing_pair(current) is None:
        return None
    return signed_command.announcement(published(current), identity_key, current)


def _validity(held_hours: Any) -> int:
    try:
        hours = float(held_hours)
    except (TypeError, ValueError):
        hours = DEFAULT_HELD_HOURS
    seconds = int(hours * 3600) + VALIDITY_MARGIN_SECONDS
    return max(3600, min(seconds, signed_command.MAX_VALIDITY_SECONDS))


def _held_hours() -> Any:
    from backend.config.config import config  # noqa: PLC0415

    return config.get("message_queue", {}).get("held_max_age_hours", 168)


def _epoch(when: Any) -> Optional[int]:
    """Epoch seconds of a datetime (naive = UTC, as the queue stores them)."""
    if when is None or isinstance(when, (int, float)):
        return None if when is None else int(when)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return int(when.timestamp())


def sign_envelope(
    envelope: Dict[str, Any], host_id: Any, starts_at: Any = None
) -> Dict[str, Any]:
    """``envelope`` as it will travel (JSON-normalized), signed for ``host_id``.

    ``starts_at`` (a datetime, or epoch seconds) is when the message may first
    be sent; its validity runs from then.  Returned unsigned when this server cannot sign
    (no ML-DSA), which agents tolerate until they hold command keys."""
    normalized = json.loads(json.dumps(envelope, default=str))
    if not isinstance(normalized, dict):
        return normalized
    normalized.pop("signature", None)
    now = int(time.time())
    pair = _usable_pair(now)
    if pair is None:
        if not _warned["unsigned"]:
            _warned["unsigned"] = True
            logger.warning(
                "Messages to agents are not signed: this server's crypto "
                "library has no ML-DSA"
            )
        return normalized
    start = max(now, _epoch(starts_at) or now)
    normalized["signature"] = signed_command.sign(
        copy.deepcopy(normalized),
        host_id,
        (pair.ed25519, pair.mldsa, pair.public.kid),
        now,
        start + _validity(_held_hours()),
    )
    return normalized


def _usable_pair(now: int) -> Optional[KeyPair]:
    """The pair that signs now; None when this server cannot sign."""
    try:
        return _signing_pair(now) if supported() else None
    except OSError as error:
        logger.error("Could not use the command-signing keys: %s", error)
        return None


def sign_statement(
    envelope: Dict[str, Any], host_id: Any, seconds: int
) -> Optional[Dict[str, Any]]:
    """``envelope`` signed for ``host_id`` and valid for ``seconds`` from now:
    a statement the agent uses at once, never queued (the root helper's
    rebind statement).  None when this server cannot sign."""
    pair = _usable_pair(int(time.time()))
    if pair is None:
        return None
    normalized = json.loads(json.dumps(envelope, default=str))
    normalized.pop("signature", None)
    now = int(time.time())
    normalized["signature"] = signed_command.sign(
        copy.deepcopy(normalized),
        host_id,
        (pair.ed25519, pair.mldsa, pair.public.kid),
        now,
        now + int(seconds),
    )
    return normalized


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=_("Rotate or replace this server's command-signing keys.")
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--rotate",
        action="store_true",
        help=_("routine rotation: the new key is used from tomorrow"),
    )
    group.add_argument(
        "--replace",
        action="store_true",
        help=_("the key was lost or stolen: a new key is used at once"),
    )
    args = parser.parse_args(argv)
    if not supported():
        print(_("This server's crypto library has no ML-DSA"), file=sys.stderr)
        return 1
    pair = rotate() if args.rotate else replace()
    print(
        _("New command-signing key %(kid)s, used from %(start)s")
        % {"kid": pair.public.kid, "start": pair.active_from}
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
