# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Size bounds for the biggest inventory messages (ROADMAP 28.5).

THREAT
------
A compromised agent sends an inventory message built to hurt the server:
millions of list entries, megabyte strings in fields the server stores per
row, or nesting deep enough to make every later walk of it expensive.  The
frame cap (100 MB) and the per-connection byte throttle bound the bytes; they
do not bound what one message makes the handlers store.

RULE
----
Before a bounded message type reaches its handler, every list and object in
it is cut to the type's item limit, every string to ``MAX_STRING`` (the JSON
blob fields of a hardware report to ``MAX_JSON_BLOB``), and anything nested
deeper than ``MAX_DEPTH`` is dropped.  The limits are far above any real
host (a full available-package catalog of 93,670 packages arrives in batches
well under them), so a real host never notices; a hostile one gets its
message handled, cut down, and a rate-limited warning names it.  The data
is decoded JSON (dicts, lists, strings, numbers), so the walk cannot fail;
if it ever did, the router's handler guard fails the message (closed).
"""

from typing import Any, Dict, List, Tuple

from backend.websocket import inbound_identity

MAX_STRING = 64 * 1024
MAX_JSON_BLOB = 4 * 1024 * 1024
MAX_DEPTH = 32

# Strings the agent fills with a JSON document (hardware_collection.py); cut
# at MAX_STRING they would no longer parse.
_JSON_BLOB_FIELDS = frozenset(
    {"hardware_details", "storage_details", "network_details"}
)

# The bound of every child-host message, whatever path it came by.
CHILD_HOST = "child_host"

# Message type -> the most entries any one list or object in it may hold.
_ITEM_LIMITS = {
    "software_inventory_update": 200_000,
    "package_updates_update": 200_000,
    "available_packages_batch": 200_000,
    "available_packages_delta": 200_000,
    "process_status_update": 50_000,
    "user_access_update": 100_000,
    "hardware_update": 10_000,
    # Discovery: the engine keeps 4,096 sightings and says it truncated; the
    # bound sits above that so the engine still sees (and reports) the cut.
    "network_discovery_report": 8_192,
    # Every child-host message, on every path to the Pro+ handlers (its own
    # message types, command_result shapes, plan output): see
    # backend/api/handlers/child_host/control.py.
    CHILD_HOST: 10_000,
}


def item_limit(message_type: Any) -> Any:
    """The item limit of a bounded message type, or None when unbounded."""
    return _ITEM_LIMITS.get(str(getattr(message_type, "value", message_type)))


def _trim_container(node: Any, limit: int, counts: Dict[str, int]) -> List[Any]:
    """Cut a list or dict to ``limit`` entries; its keys (or indexes)."""
    if len(node) > limit:
        counts["entries"] += len(node) - limit
        if isinstance(node, list):
            del node[limit:]
        else:
            for key in list(node)[limit:]:
                del node[key]
    return list(range(len(node))) if isinstance(node, list) else list(node)


def _bound_child(node: Any, key: Any, depth: int, state: Tuple) -> None:
    """Bound one value inside ``node``; queue containers for the walk."""
    counts, stack = state
    value = node[key]
    if isinstance(value, str):
        cap = MAX_JSON_BLOB if key in _JSON_BLOB_FIELDS else MAX_STRING
        if len(value) > cap:
            node[key] = value[:cap]
            counts["strings"] += 1
    elif isinstance(value, (dict, list)):
        if depth >= MAX_DEPTH:
            node[key] = None
            counts["too_deep"] += 1
        else:
            stack.append((value, depth + 1))


def _walk(root: Any, limit: int) -> Dict[str, int]:
    """Bound ``root`` in place, without recursion; what was cut."""
    counts = {"entries": 0, "strings": 0, "too_deep": 0}
    stack: List[Tuple[Any, int]] = [(root, 1)]
    state = (counts, stack)
    while stack:
        node, depth = stack.pop()
        for key in _trim_container(node, limit, counts):
            _bound_child(node, key, depth, state)
    return counts


def bound(message_type: Any, message_data: Any, host_id: Any = None) -> Any:
    """``message_data`` cut to its type's bounds (in place), logged when
    anything was cut.  Types without bounds pass through untouched."""
    limit = item_limit(message_type)
    if limit is None or not isinstance(message_data, dict):
        return message_data
    counts = _walk(message_data, limit)
    if any(counts.values()):
        inbound_identity.trimmed(
            "over its size bounds",
            message_type,
            host_id,
            ", ".join(f"{name}={count}" for name, count in counts.items() if count),
        )
    return message_data
