# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's parsers of agent-supplied JSON, and its validators of values
that reach a command line or a root-read file, fuzzed (ROADMAP 28.7).

Parsers: an agent's os_details (JSON text or an object), its time-service
claim, its configured time servers -- any value in, a dict / clean fields
out, never an exception.  Validators: what each accepts meets its rule; what
it refuses, it refuses with its own error type."""

import json
import string
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from hypothesis import example, given
from hypothesis import strategies as st

from backend.api import backups
from backend.api.child_host_models import check_child_hostname, check_child_username
from backend.api.handlers import time_status_handlers as time_status
from backend.services import airgap_tools, kernel_boots, os_family
from tests.fuzz.fuzz_support import json_objects, json_values, text

# ------------------------------------------------------------------ parsers


def _as_text(value):
    try:
        return json.dumps(value, allow_nan=True)
    except (TypeError, ValueError):
        return "{"


@given(json_values, st.booleans())
@example("[" * 100000, False)
@example('{"a": NaN}', False)
@example(b"\xff\xfe", False)
def test_os_details_parse_to_a_dict(value, as_text):
    """``os_family.details_of``: JSON text or an object in, a dict out."""
    raw = _as_text(value) if as_text else value
    try:
        parsed = os_family.details_of(raw)
    except RecursionError:  # pragma: no cover - the property below
        pytest.fail("deeply nested os_details crashed the parser")
    assert isinstance(parsed, dict)


@given(json_values, st.booleans())
def test_reported_kernel_is_text_or_none(value, as_text):
    """``kernel_boots.reported_running`` of any os_details."""
    host = SimpleNamespace(os_details=_as_text(value) if as_text else value)
    found = kernel_boots.reported_running(host)
    assert found is None or isinstance(found, str)


@given(json_objects)
@example({"service": ["chrony"], "stratum": float("inf"), "servers": "x"})
@example({"reported_offset_ms": float("nan"), "configured_servers": [1, None]})
def test_time_claim_stores_clean_fields(payload):
    """A time-service claim: known service or None, bounded text, no raise."""
    host = SimpleNamespace()
    time_status.apply_claim(host, payload)
    assert host.time_service in time_status._SERVICES | {None}
    source = getattr(host, "time_source", None)
    assert source is None or (isinstance(source, str) and len(source) <= 255)


@given(json_values)
def test_configured_servers_parse(value):
    """The stored server list reads back as a list or None."""
    host = SimpleNamespace(time_configured_servers=_as_text(value))
    found = time_status.configured_servers(host)
    assert found is None or isinstance(found, list)


# ----------------------------------------------------------- validators

_NAME_CHARS = string.ascii_letters + string.digits + "._+~-"
_entries = st.fixed_dictionaries(
    {},
    optional={
        "name": st.one_of(text, st.text(alphabet=_NAME_CHARS, min_size=1)),
        "url": st.one_of(text, st.just("https://example.com/x.deb")),
        "sha256": st.one_of(text, st.just("a" * 64)),
    },
)


@given(st.lists(_entries, max_size=6))
@example([{"name": "-o/tmp/x", "url": "https://h/x", "sha256": "a" * 64}])
@example([{"name": "x", "url": "https://h/x\n-K/etc/x", "sha256": "a" * 64}])
@example([{"name": "x\n", "url": "https://h/x", "sha256": "a" * 64}])
def test_airgap_index_items_that_reach_curl(items):
    """What survives ``safe_items`` is a bare name, a one-word https URL and a
    hex digest: nothing that curl or sha256sum would read as an option."""
    for item in airgap_tools.safe_items(items):
        name, url = item["name"], item["url"]
        assert name[0] not in "-." and "/" not in name and "\n" not in name
        assert url.startswith("https://") and not any(c.isspace() for c in url)
        assert all(c in "0123456789abcdef" for c in item["sha256"])


@given(text)
@example("web01\n")
@example("-oProxyCommand=id")
@example("a" * 254)
def test_child_host_names(value):
    """A child host name is a DNS name or ValueError; a user name likewise."""
    for check in (check_child_hostname, check_child_username):
        try:
            accepted = check(value)
        except ValueError:
            continue
        assert accepted == value
        assert not accepted.startswith("-")
        assert all(c.isascii() and (c.isalnum() or c in "._-") for c in accepted)


@given(st.lists(text, max_size=4))
@example(["/data\n!/etc"])
@example(["# comment"])
@example([" /lead"])
def test_backup_path_rules_are_single_lines(patterns):
    """Each accepted path rule is one line of a restate rules file."""
    try:
        backups._validate_path_rules(patterns)  # pylint: disable=protected-access
    except HTTPException as refused:
        assert refused.status_code == 422
        return
    for pattern in patterns:
        assert pattern and pattern == pattern.strip()
        assert not pattern.startswith("#")
        assert not any(ord(c) < 32 or ord(c) == 127 for c in pattern)
        assert len(pattern) <= backups.MAX_PATH_RULE
