# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Strategies shared by the server's fuzz tests (the agent's mirror:
sysmanage-agent tests/fuzz/fuzz_support.py)."""

import uuid
from datetime import datetime, timezone

from hypothesis import strategies as st

# Strings a hostile agent would try: options, paths, URLs, control and
# invisible characters, very long values.
NASTY_STRINGS = [
    "",
    " ",
    "\x00",
    "\n",
    "\r\n",
    "a\nb",
    "web01\n",
    "-",
    "--",
    "--help",
    ".",
    "..",
    "../../etc/passwd",
    "/",
    "//etc/shadow",
    "/etc/shadow",
    "https://evil/x",
    "http://[x",
    "$(id)",
    "`id`",
    "a;id",
    "a|id",
    "C:\\Windows\\System32",
    "\\\\server\\share",
    "\u202eevil",
    "\u2028",
    "\x85",
    "\ud800",
    "\U0001f600",
    "Z",
    "1970-01-01T00:00:00Z",
    "not-a-uuid",
    "a" * 5000,
]

text = st.one_of(
    st.sampled_from(NASTY_STRINGS),
    st.text(max_size=40),
    st.text(alphabet=st.characters(codec="ascii"), max_size=40),
)
scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.integers(min_value=-(2**70), max_value=2**70),
    st.floats(allow_nan=True, allow_infinity=True),
    text,
)
json_values = st.recursive(
    scalars,
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(text, children, max_size=5),
    ),
    max_leaves=20,
)
json_objects = st.dictionaries(text, json_values, max_size=6)

# Message types the server knows, and some it does not.
MESSAGE_TYPES = [
    "system_info",
    "heartbeat",
    "command",
    "command_result",
    "command_acknowledgment",
    "error",
    "os_version_update",
    "hardware_update",
    "user_access_update",
    "software_inventory_update",
    "package_updates_update",
    "available_packages_batch",
    "script_execution_result",
    "diagnostic_collection_result",
    "host_approved",
    "network_discovery_report",
    "process_status_update",
    "child_host_list_update",
    "no_such_type",
]


def now_iso() -> str:
    """A timestamp the server accepts (inside its 30-minute window)."""
    return datetime.now(timezone.utc).isoformat()


@st.composite
def envelopes(draw):
    """A message whose envelope fields are well-formed or junk, per field,
    with junk or plausible data: the shape a hostile agent controls."""
    message = draw(json_objects)
    if draw(st.booleans()):
        message["message_type"] = draw(st.sampled_from(MESSAGE_TYPES))
    if draw(st.booleans()):
        message["message_id"] = str(uuid.uuid4())
    if draw(st.booleans()):
        message["timestamp"] = now_iso()
    if draw(st.booleans()):
        message["data"] = draw(st.one_of(json_objects, json_values))
    if draw(st.booleans()):
        message["execution_id"] = draw(st.one_of(st.just(str(uuid.uuid4())), text))
    return message


# Any frame an agent could send: an envelope, any JSON value, or not JSON.
frames = st.one_of(envelopes(), json_values, st.just("not json"), text)
