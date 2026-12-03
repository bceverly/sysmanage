# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every enabled package source a host installs from (ROADMAP 27.2).

The agent sends them with its third-party repository report
(``package_sources``: apt, dnf/yum and zypper sources, the main archive and
mirrors included).  A restore drill's sandbox copy of the host may reach
these and nothing else, so an agent that has never reported them (too old)
leaves the list unknown -- and the drill refuses rather than guess.
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from backend.persistence import models

MAX_SOURCES = 200
# Read from this machine itself: nothing to allow on the network.
LOCAL_SCHEMES = ("file", "cdrom", "copy")


def record(db: Session, host_id: Any, message: Dict[str, Any]) -> bool:
    """Keep the host's reported sources; False (nothing kept) when the
    message has none -- an older agent's report."""
    sources = message.get("package_sources")
    if not isinstance(sources, list) or host_id is None:
        return False
    host = db.get(models.Host, host_id)
    if host is None:
        return False
    kept = []
    for item in sources[:MAX_SOURCES]:
        if isinstance(item, dict) and isinstance(item.get("url"), str):
            kept.append(
                {"url": item["url"][:1000], "kind": str(item.get("kind", ""))[:16]}
            )
    host.package_sources = json.dumps(kept)
    host.package_sources_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return True


def _source_url(source: Any) -> str:
    return source.get("url", "") if isinstance(source, dict) else ""


def _destination(url: str) -> Tuple[Optional[Tuple[str, int]], bool]:
    """``(host and port, reachable)`` of one source: no destination for a
    local one (reachable) or one a drill cannot allow by name (not)."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None, False
    if parts.scheme in LOCAL_SCHEMES:
        return None, True
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None, False
    return (parts.hostname, port or (443 if parts.scheme == "https" else 80)), True


def destinations(
    host: models.Host,
) -> Tuple[Optional[List[Tuple[str, int]]], List[str]]:
    """``(hosts and ports, unreachable)`` of the host's sources: None when
    it has never reported them; local ones (``file:``) need nothing; one
    with a scheme a drill cannot allow by name is returned as unreachable."""
    text = getattr(host, "package_sources", None)
    if text is None:
        return None, []
    try:
        sources = json.loads(text)
    except ValueError:
        return None, []
    found: List[Tuple[str, int]] = []
    unreachable: List[str] = []
    for source in sources if isinstance(sources, list) else []:
        url = _source_url(source)
        dest, reachable = _destination(url)
        if not reachable:
            unreachable.append(url)
        elif dest is not None and dest not in found:
            found.append(dest)
    return found, unreachable
