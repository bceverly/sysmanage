# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's poll keys for sealed HTTP polling (pq_poll.py).

One file, ``server-poll-keys.json`` beside the ML-DSA identity key in the
certificates directory, is the only state the workers share: each reads it
(re-reading when it changes) and any of them may rotate it.

ROTATION
--------
A key is published until ROTATE_BEFORE_SECONDS before it expires; then the
next worker to need it writes a new current key.  Agents stop using a key
REFRESH_MARGIN_SECONDS (1 h) before its expiry, and ROTATE_BEFORE_SECONDS
(2 h) is larger, so a key an agent has just fetched always has time left.
Older keys stay -- to open polls from agents that fetched them earlier --
until they expire, and are then deleted: a recorded poll can no longer be
opened once its key is gone (forward secrecy per rotation period).

Two workers rotating at once is harmless: both write a complete file with
``os.replace`` (whole-file, atomic), one wins, and an agent that fetched the
loser's key gets "unknown poll key" on its next poll, fetches again and
retries.  A lock file keeps that rare.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Dict, Optional, Tuple

from backend.security import pq_channel, pq_poll
from backend.security.certificate_manager import certificate_manager
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.poll_keys")

KEY_FILE = "server-poll-keys.json"
ROTATE_BEFORE_SECONDS = 2 * 3600
_LOCK_STALE_SECONDS = 30
_LOCK_WAIT_STEPS = 20
_LOCK_WAIT_STEP_SECONDS = 0.1
_FILE_VERSION = 1

_cache_lock = threading.Lock()
_cache: Dict[str, object] = {"mtime": None, "keys": {}}


def key_path():
    return certificate_manager.cert_dir / KEY_FILE


def _read(path) -> Dict[str, pq_poll.PollKey]:
    """Every unexpired key in the file, by id ({} when there is no file)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        # Loud: an unreadable file means every sealed poll fails until it is
        # rewritten, which the next rotation does.
        logger.error("Poll key file %s is unreadable (%s); replacing it", path, error)
        return {}
    keys = {}
    now = time.time()
    for record in data.get("keys", []) if isinstance(data, dict) else []:
        try:
            key = pq_poll.PollKey.from_record(record)
        except (KeyError, TypeError, ValueError, pq_channel.ChannelError) as error:
            logger.error("Skipping an unusable poll key in %s: %s", path, error)
            continue
        if key.not_after > now:
            keys[key.kid] = key
    return keys


def _write(path, keys: Dict[str, pq_poll.PollKey]) -> None:
    body = json.dumps(
        {"v": _FILE_VERSION, "keys": [key.to_record() for key in keys.values()]}
    )
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.replace(tmp, path)


def _take_lock(path) -> bool:
    lock = path.with_name(f"{path.name}.lock")
    try:
        if time.time() - lock.stat().st_mtime > _LOCK_STALE_SECONDS:
            lock.unlink()  # a worker died mid-rotation
    except FileNotFoundError:
        logger.debug("no stale poll-key lock at %s", lock)
    try:
        os.close(os.open(str(lock), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        return True
    except FileExistsError:
        return False


def _release_lock(path) -> None:
    try:
        path.with_name(f"{path.name}.lock").unlink()
    except FileNotFoundError:
        logger.debug("poll-key lock for %s was already gone", path)


def keys() -> Dict[str, pq_poll.PollKey]:
    """The unexpired poll keys by id, re-read when the file changes."""
    path = key_path()
    try:
        mtime: Optional[float] = path.stat().st_mtime
    except FileNotFoundError:
        mtime = None
    with _cache_lock:
        if mtime is None or mtime != _cache["mtime"]:
            _cache["keys"] = _read(path) if mtime is not None else {}
            _cache["mtime"] = mtime
        return dict(_cache["keys"])  # type: ignore[arg-type]


def _newest(found: Dict[str, pq_poll.PollKey]) -> Optional[pq_poll.PollKey]:
    return max(found.values(), key=lambda key: key.not_after, default=None)


def current() -> pq_poll.PollKey:
    """The key to publish now, rotating when the newest is close to expiry."""
    found = keys()
    newest = _newest(found)
    if newest is not None and newest.not_after - time.time() > ROTATE_BEFORE_SECONDS:
        return newest
    path = key_path()
    if not _take_lock(path):
        # Another worker is rotating.  A still-valid key serves meanwhile;
        # with none, wait (briefly) for that worker's file.
        for _attempt in range(_LOCK_WAIT_STEPS):
            if newest is not None:
                return newest
            time.sleep(_LOCK_WAIT_STEP_SECONDS)
            newest = _newest(keys())
        if newest is not None:
            return newest
        raise pq_channel.ChannelError("the poll key is being created; try again")
    try:
        found = _read(path)  # what is on disk now, not this worker's cache
        newest = _newest(found)
        if newest is None or newest.not_after - time.time() <= ROTATE_BEFORE_SECONDS:
            newest = pq_poll.PollKey.generate()
            found[newest.kid] = newest
            _write(path, found)
            logger.info("Rotated the sealed-poll key (now %s)", newest.kid)
        return newest
    finally:
        _release_lock(path)


def publish(signing_key, features=None) -> Tuple[dict, pq_poll.PollKey]:
    """``(signed document, key)`` for the poll-key endpoint; ``features`` go
    inside the signed body (pq_poll.publication)."""
    key = current()
    return pq_poll.publication(key, signing_key, features), key
