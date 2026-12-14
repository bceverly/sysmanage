# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/check_npm_audit.py: the npm audit gate and its ignore file."""

import datetime as dt
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "check_npm_audit", ROOT / "scripts" / "check_npm_audit.py"
)
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)

TODAY = dt.date(2026, 12, 14)
HIGH = {
    "source": 1,
    "name": "foo",
    "title": "prototype pollution",
    "url": "https://github.com/advisories/GHSA-abcd-efgh-ijkl",
    "severity": "high",
}
REPORT = {
    "vulnerabilities": {
        "foo": {"severity": "high", "via": [HIGH]},
        "bar": {"severity": "high", "via": ["foo"]},
        "baz": {
            "severity": "moderate",
            "via": [
                {
                    "source": 2,
                    "name": "baz",
                    "title": "minor",
                    "url": "https://github.com/advisories/GHSA-zzzz-zzzz-zzzz",
                    "severity": "moderate",
                }
            ],
        },
    }
}


def _ignore(tmp_path, body):
    path = tmp_path / ".npm-audit-ignore.yml"
    path.write_text(body, encoding="utf-8")
    return path


def test_high_advisory_fails_and_moderate_does_not():
    failures, ignored, stale = gate.evaluate(REPORT, {})
    assert len(failures) == 1 and "GHSA-abcd-efgh-ijkl" in failures[0]
    assert not ignored and not stale


def test_clean_report_passes():
    assert gate.evaluate({"vulnerabilities": {}}, {}) == ([], [], [])


def test_valid_ignore_skips_and_stale_is_reported():
    ignores = {"GHSA-abcd-efgh-ijkl": "no fix yet", "GHSA-1111-2222-3333": "old"}
    failures, ignored, stale = gate.evaluate(REPORT, ignores)
    assert not failures
    assert len(ignored) == 1
    assert stale == ["GHSA-1111-2222-3333"]


def test_ignore_entry_needs_reason_and_expiry(tmp_path):
    path = _ignore(
        tmp_path,
        "advisories:\n"
        "  - id: GHSA-abcd-efgh-ijkl\n"
        "    expires: 2027-01-01\n"
        "  - id: GHSA-1111-2222-3333\n"
        "    reason: x\n",
    )
    ids, problems = gate.load_ignores(path, TODAY)
    assert not ids
    assert any("no reason" in p for p in problems)
    assert any("no expires" in p for p in problems)


def test_ignore_expiry_window(tmp_path):
    path = _ignore(
        tmp_path,
        "advisories:\n"
        "  - id: GHSA-abcd-efgh-ijkl\n"
        "    reason: ok\n"
        "    expires: 2027-03-14\n"
        "  - id: GHSA-1111-2222-3333\n"
        "    reason: too far\n"
        "    expires: 2027-03-15\n"
        "  - id: GHSA-4444-5555-6666\n"
        "    reason: expired\n"
        "    expires: 2026-12-13\n"
        "  - id: not-an-advisory\n"
        "    reason: bad id\n"
        "    expires: 2027-01-01\n",
    )
    ids, problems = gate.load_ignores(path, TODAY)
    assert list(ids) == ["GHSA-abcd-efgh-ijkl"]
    assert any("more than 90 days" in p for p in problems)
    assert any("expired on 2026-12-13" in p for p in problems)
    assert any("no GHSA" in p for p in problems)


def test_id_case_is_normalized(tmp_path):
    path = _ignore(
        tmp_path,
        "advisories:\n"
        "  - id: ghsa-ABCD-efgh-IJKL\n"
        "    reason: ok\n"
        "    expires: 2027-01-01\n",
    )
    ids, _ = gate.load_ignores(path, TODAY)
    assert gate.evaluate(REPORT, ids)[0] == []


def test_main_reads_a_saved_report(tmp_path, capsys):
    report = tmp_path / "audit.json"
    report.write_text(json.dumps(REPORT), encoding="utf-8")
    assert gate.main(["--report", str(report)]) == 1
    assert "GHSA-abcd-efgh-ijkl" in capsys.readouterr().out
    report.write_text(json.dumps({"vulnerabilities": {}}), encoding="utf-8")
    assert gate.main(["--report", str(report)]) == 0


def test_committed_ignore_file_is_valid():
    _, problems = gate.load_ignores(ROOT / "frontend" / gate.IGNORE_NAME)
    assert not problems
