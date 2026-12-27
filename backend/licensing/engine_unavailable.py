# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Entitled Pro+ engines the license server has no build of for this server.

The license server answers a version check with the engines it can serve
this server's platform, architecture and Python version, and (since
2026-12-26) the entitled engines it cannot: no build yet for that platform
or that Python.  Before, those engines were simply never downloaded and the
feature was missing with no reason given -- or, on a BSD with a Python that
has no exact build, an old abi3 build from months before was served.

The version check runs in one worker (the leader), but every worker answers
``GET /api/v1/license/module-compat``, so the list is kept in a small JSON
file in the modules directory, rewritten after every successful check.
"""

import json
import logging
import os
import tempfile
import time
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

FILE_NAME = ".unavailable-engines.json"
_CODE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def _path(modules_path: str) -> str:
    return os.path.join(modules_path, FILE_NAME)


def _valid_code(code: Any) -> bool:
    return isinstance(code, str) and 0 < len(code) <= 64 and set(code) <= _CODE_CHARS


def record(
    modules_path: str, unavailable: Any, platform_info: Dict[str, str]
) -> List[Dict[str, str]]:
    """Save the license server's ``unavailable`` list; returns what was saved.

    Malformed entries are dropped (the answer comes over the network)."""
    entries: List[Dict[str, str]] = []
    for item in unavailable if isinstance(unavailable, list) else []:
        if not isinstance(item, dict) or not _valid_code(item.get("code")):
            continue
        entries.append(
            {
                "code": item["code"],
                "reason": str(item.get("reason") or "no_build_for_platform")[:64],
                "message": str(item.get("message") or "")[:500],
                "platform": str(platform_info.get("platform", ""))[:32],
                "architecture": str(platform_info.get("architecture", ""))[:32],
                "python_version": str(platform_info.get("python_version", ""))[:16],
            }
        )
    if not entries:
        _clear(modules_path)
        return entries
    body = {"checked_at": time.time(), "unavailable": entries}
    try:
        os.makedirs(modules_path, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=modules_path, prefix=".unavailable-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(body, handle)
        os.replace(tmp, _path(modules_path))
    except OSError as exc:
        logger.warning("Could not save the unavailable Pro+ engines: %s", exc)
    for entry in entries:
        logger.warning(
            "Pro+ engine %s is not available for this server: %s",
            entry["code"],
            entry["message"] or entry["reason"],
        )
    return entries


def _clear(modules_path: str) -> None:
    """Nothing is unavailable: remove the old list (never write an empty one)."""
    try:
        os.remove(_path(modules_path))
    except FileNotFoundError:
        logger.debug("No list of unavailable Pro+ engines to clear")
    except OSError as exc:
        logger.warning("Could not clear the unavailable Pro+ engines: %s", exc)


def load(modules_path: str) -> List[Dict[str, str]]:
    """The engines the last version check found unavailable (empty if none)."""
    try:
        with open(_path(modules_path), encoding="utf-8") as handle:
            body = json.load(handle)
    except (OSError, ValueError):
        return []
    found = body.get("unavailable") if isinstance(body, dict) else None
    if not isinstance(found, list):
        return []
    return [e for e in found if isinstance(e, dict) and _valid_code(e.get("code"))]
