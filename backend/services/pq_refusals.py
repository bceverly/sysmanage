# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Agents refused for connecting with classical key exchange (28.18).

With "Refuse classical connections" on, nginx hands an agent request that
arrived over a classical connection to ``/api/agent/pq-refused`` instead of
answering it itself (scripts/render_nginx_configs.py), so the refusal is seen:
the settings card lists each one and every page shows an error while any are
recent.  The admin then treats it as a threat or, for a host they know (a
laptop that was away), allows classical connections again, upgrades its agent
and refuses them again (Bryan, 2026-12-10).

Kept in ``pq-refused.json`` beside the flag file nginx reads -- installation
wide, like the setting itself -- one entry per host (or, for a caller whose
credentials do not verify, per address and claimed name), capped, written
atomically under a lock so every worker can record.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from backend.services import post_quantum

logger = logging.getLogger(__name__)

FILE_NAME = "pq-refused.json"
MAX_ENTRIES = 200
RECENT_DAYS = 7
# A host retrying every few seconds is not a disk write each time: at most
# one recorded attempt per host (or caller) a minute per worker, so ``count``
# counts minutes with attempts rather than every retry.
REWRITE_AFTER_SECONDS = 60

_last_write: Dict[str, float] = {}


def path() -> str:
    return os.path.join(os.path.dirname(post_quantum.flag_path()), FILE_NAME)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _load() -> List[Dict]:
    try:
        with open(path(), encoding="utf-8") as handle:
            entries = json.load(handle)
    except (OSError, ValueError):
        return []
    return (
        [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    )


def _save(entries: List[Dict]) -> None:
    target = path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = f"{target}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(entries, handle)
    os.replace(tmp, target)


def _clip(value, limit: int = 255) -> Optional[str]:
    if value is None:
        return None
    text = "".join(ch for ch in str(value) if ch.isprintable())[:limit]
    return text or None


def record(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    address: Optional[str],
    path_tried: Optional[str],
    host_id: Optional[str],
    name: Optional[str],
    verified: bool,
    now: Optional[datetime] = None,
) -> Dict:
    """Note one refused attempt; returns its entry.

    ``host_id`` counts only when ``verified`` (its token checked out); an
    unverified claim is kept as a claim, never as the host's identity."""
    when = now or _now()
    host_id = _clip(host_id, 64) if verified else None
    key = f"host:{host_id}" if host_id else f"addr:{_clip(address)}|{_clip(name)}"
    entries = _load()
    entry = next((e for e in entries if e.get("key") == key), None)
    if entry is None:
        entry = {"key": key, "first_seen": when.isoformat(), "count": 0}
        entries.append(entry)
    entry.update(
        host_id=host_id,
        verified=bool(host_id),
        name=_clip(name),
        address=_clip(address, 64),
        path=_clip(path_tried, 128),
        last_seen=when.isoformat(),
        count=int(entry.get("count", 0)) + 1,
    )
    entries.sort(key=lambda e: e.get("last_seen", ""), reverse=True)
    stamp = time.monotonic()
    if stamp - _last_write.get(key, -REWRITE_AFTER_SECONDS) >= REWRITE_AFTER_SECONDS:
        _last_write[key] = stamp
        _save(entries[:MAX_ENTRIES])
    return entry


def recent(now: Optional[datetime] = None) -> List[Dict]:
    """Attempts seen in the last week, newest first (what the UI shows)."""
    cutoff = ((now or _now()) - timedelta(days=RECENT_DAYS)).isoformat()
    return [
        {k: v for k, v in e.items() if k != "key"}
        for e in _load()
        if e.get("last_seen", "") >= cutoff
    ]


def clear() -> None:
    """Forget every recorded attempt (an admin has dealt with them)."""
    _last_write.clear()
    try:
        os.remove(path())
    except FileNotFoundError:
        logger.debug("no refused-attempts file to clear at %s", path())
