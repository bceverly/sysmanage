# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fuzzing what the server takes from agents (ROADMAP 28.7).

Every message an agent sends is hostile until a validator says otherwise: a
compromised host can send any bytes.  These property tests (hypothesis) throw
arbitrary JSON-shaped input -- wrong types, missing keys, huge strings, nested
junk, unknown message types, unicode, NUL, newlines -- at the server's inbound
WebSocket path, its size bounds, its parsers of agent-supplied JSON and its
validators of values that reach a command line, and check that

* nothing raises out of them, and a malformed message is refused by
  validation (an error sent back), never by the generic crash handler;
* what a validator accepts meets its documented rule.

The agent has the mirror image (sysmanage-agent tests/fuzz, ROADMAP 28.2).

Profiles (``HYPOTHESIS_PROFILE``):

``ci`` (default)  a modest, derandomized example count, so the normal
                  ``pytest tests/`` run (CI) stays fast and gives the same
                  answer on every run.
``fuzz``          ``make fuzz``: many random examples, for a deep local run.
"""

import os

import pytest
from hypothesis import HealthCheck, settings

_SUPPRESSED = [HealthCheck.function_scoped_fixture, HealthCheck.too_slow]

settings.register_profile(
    "ci",
    max_examples=40,
    deadline=None,
    derandomize=True,
    database=None,
    print_blob=True,
    suppress_health_check=_SUPPRESSED,
)
settings.register_profile(
    "fuzz",
    max_examples=int(os.environ.get("FUZZ_EXAMPLES") or 5000),
    deadline=None,
    print_blob=True,
    suppress_health_check=_SUPPRESSED + [HealthCheck.filter_too_much],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))


def _encodable(text: str) -> str:
    """``text`` with lone surrogates escaped: pytest-xdist cannot send a
    report holding one, and a fuzz failure's captured log often does."""
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):  # pylint: disable=unused-argument
    """Make every fuzz report UTF-8 clean before xdist serializes it."""
    outcome = yield
    report = outcome.get_result()
    report.sections = [(name, _encodable(text)) for name, text in report.sections]
    if report.longrepr is not None:
        text = str(report.longrepr)
        if _encodable(text) != text:
            report.longrepr = _encodable(text)
