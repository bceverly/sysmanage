# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a host's agent is running for the server, and what waits behind it.

The agent runs the server's commands one at a time, so an update can sit
behind a long malware scan: t14's updates waited behind a scan for most of
an hour and looked as if they had not taken (2026-11-30).  The agent's
heartbeat now says what it is running and what is queued; the Updates page
shows a queued update as "Waiting", and says on what.

Only a recent report counts: an agent that stopped sending heartbeats is not
"busy", it is gone, and the host's status says so.
"""

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Optional

logger = logging.getLogger(__name__)

# Heartbeats come every minute or so: three missed and the report is stale.
FRESH_FOR = timedelta(minutes=5)
MAX_WAITING = 20
_TEXT = 64


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _entry(raw: Any, when_key: str) -> Optional[Dict[str, Optional[str]]]:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("command_type")
    if not isinstance(kind, str) or not kind:
        return None
    when = raw.get(when_key)
    return {
        "command_type": kind[:_TEXT],
        "command_id": str(raw.get("command_id") or "")[:_TEXT] or None,
        when_key: when[:40] if isinstance(when, str) else None,
    }


def clean(raw: Any) -> Optional[Dict[str, Any]]:
    """The heartbeat's ``activity``, kept only in its own shape."""
    if not isinstance(raw, dict):
        return None
    waiting = raw.get("waiting") if isinstance(raw.get("waiting"), list) else []
    return {
        "running": _entry(raw.get("running"), "started_at"),
        "waiting": [
            e for e in (_entry(w, "queued_at") for w in waiting[:MAX_WAITING]) if e
        ],
    }


def note(host, raw: Any, now: Optional[datetime] = None) -> None:
    """Store a heartbeat's activity on ``host`` (an older agent sends none)."""
    activity = clean(raw)
    if activity is None:
        return
    host.agent_activity = json.dumps(activity, sort_keys=True)
    host.agent_activity_at = now or _utcnow()


def current(host, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The host's activity if its agent reported it recently, else None."""
    at = getattr(host, "agent_activity_at", None)
    text = getattr(host, "agent_activity", None)
    if not isinstance(text, str) or not isinstance(at, datetime):
        return None
    if at + FRESH_FOR < (now or _utcnow()):
        return None
    try:
        activity = json.loads(text)
    except ValueError:
        return None
    return activity if isinstance(activity, dict) else None


def waiting_for(hosts: Iterable[Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """``{host id: what that host's agent is running, or None}`` for the
    hosts given: an update the server sent shows what it waits behind."""
    out = {}
    for host in hosts:
        activity = current(host, now)
        out[str(host.id)] = {
            "running": (activity or {}).get("running"),
            "reported": activity is not None,
        }
    return out
