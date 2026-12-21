# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's door for agent messages, fuzzed (ROADMAP 28.7).

``backend.api.agent._process_websocket_message`` takes every WebSocket frame
an agent sends.  Whatever the frame, it must finish without raising, and a
malformed message must be refused by validation (an error back to the agent),
never reach the generic "processing_error" crash handler: that path logs a
traceback per frame and confirms nothing, so the agent sends it again."""

import asyncio
import json
import math
from unittest.mock import MagicMock, patch

from hypothesis import example, given
from hypothesis import strategies as st

from backend.api import agent as agent_api
from backend.security.communication_security import websocket_security
from backend.websocket import inbound_identity, message_bounds
from backend.websocket.messages import create_message
from tests.fuzz.fuzz_support import envelopes, frames, json_values, now_iso, text


class FakeConnection:
    """What the door reads from a connection, and what it sends back."""

    def __init__(self):
        self.agent_id = "fuzz-connection"
        self.host_id = None
        self.hostname = None
        self.delivery_confirmation = True
        self.sent = []

    async def send_message(self, message):
        """Record what the server answered."""
        self.sent.append(message)


def _error_types(connection):
    return [
        m.get("error_type")
        for m in connection.sent
        if isinstance(m, dict) and m.get("error_type")
    ]


def _frame_text(frame):
    """A frame as the agent's socket delivers it: text."""
    if isinstance(frame, str):
        return frame
    return json.dumps(frame, allow_nan=True)


def _run(frame):
    connection = FakeConnection()
    handled = []

    async def _time_sensitive(message, _connection, _db):
        handled.append(message)

    def _enqueue(message, _connection, _db):
        handled.append(message)
        return "stored"

    with patch.object(
        agent_api, "_handle_time_sensitive_message", _time_sensitive
    ), patch.object(agent_api, "_enqueue_inbound_message", _enqueue):
        asyncio.run(
            agent_api._process_websocket_message(  # pylint: disable=protected-access
                _frame_text(frame), connection, MagicMock(), "fuzz-connection"
            )
        )
    return connection, handled


# Found by this suite (2026-12-20), each crashed into "processing_error":
# a frame that is not an object, a message_type or message_id that is not
# text, and a well-formed envelope whose data is not an object.
_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


@given(frames)
@example([1, 2, 3])
@example("[" * 100000)
@example("null")
@example(
    {"message_type": "heartbeat", "message_id": 1234567890, "timestamp": now_iso()}
)
@example({"message_type": ["heartbeat"], "message_id": _ID, "timestamp": now_iso()})
@example(
    {
        "message_type": "heartbeat",
        "message_id": _ID,
        "timestamp": now_iso(),
        "data": ["x"],
    }
)
@example(
    {
        "message_type": "system_info",
        "message_id": _ID,
        "timestamp": now_iso(),
        "data": "x",
    }
)
@example(
    {
        "message_type": "hardware_update",
        "message_id": _ID,
        "timestamp": now_iso(),
        "data": 7,
    }
)
def test_no_frame_reaches_the_crash_handler(frame):
    """Any frame: no exception out, and never ``processing_error``."""
    connection, _handled = _run(frame)
    assert "processing_error" not in _error_types(connection)


@given(frames)
def test_a_refused_frame_is_never_handled(frame):
    """An error sent back means nothing was handled or queued."""
    connection, handled = _run(frame)
    if _error_types(connection):
        assert not handled


@given(json_values)
@example({"message_type": "heartbeat", "message_id": 1, "timestamp": "x"})
@example({"message_id": ["a"] * 30})
def test_integrity_check_never_raises(message):
    """Any decoded JSON: a verdict and a reason, never an exception."""
    verdict = websocket_security.validate_message_integrity(message, "fuzz")
    valid, reason = verdict
    assert isinstance(valid, bool)
    assert isinstance(reason, str)
    assert valid or reason


@given(envelopes())
def test_a_valid_message_builds(message):
    """What the integrity check passes, the message factory can build."""
    valid, _reason = websocket_security.validate_message_integrity(message, "fuzz")
    if valid:
        built = create_message(message)
        assert built.message_type == message.get("message_type")


def _deepest(node, depth=1):
    if isinstance(node, dict):
        node = list(node.values())
    if isinstance(node, list) and node:
        return max(_deepest(child, depth + 1) for child in node)
    return depth


def _sizes_ok(node, limit):
    if isinstance(node, (dict, list)):
        children = list(node.values()) if isinstance(node, dict) else node
        return len(children) <= limit and all(_sizes_ok(c, limit) for c in children)
    if isinstance(node, str):
        return len(node) <= message_bounds.MAX_STRING
    return True


@given(st.sampled_from(["software_inventory_update", "hardware_update"]), json_values)
def test_bounds_hold_for_any_shape(message_type, data):
    """Bounded types come out within their item, string and depth limits."""
    message = {"payload": data}
    out = message_bounds.bound(message_type, message, "host")
    limit = message_bounds.item_limit(message_type)
    assert _sizes_ok(out, limit)
    assert _deepest(out) <= message_bounds.MAX_DEPTH + 1


@given(json_values)
@example("web01\n")
@example("a" * 300)
def test_hostname_and_ip_cleaners_never_raise(value):
    """The identity helpers take anything an agent claims."""
    host = inbound_identity.clean_hostname(value)
    address = inbound_identity.clean_ip(value)
    assert host is None or (isinstance(host, str) and "\n" not in host)
    assert address is None or isinstance(address, str)
    inbound_identity.claims_other_host(value, "0f8fad5b-d9cb-469f-a165-70867728950e")


@given(text, st.floats(allow_nan=True, allow_infinity=True))
def test_non_finite_numbers_never_raise(key, number):
    """JSON ``NaN``/``Infinity`` (Python's json accepts them) never crash it."""
    frame = {"message_type": "heartbeat", key: number}
    connection, _handled = _run(frame)
    assert "processing_error" not in _error_types(connection)
    assert math.isnan(number) or isinstance(number, float)
