#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""npm audit gate for the web UI: high and critical advisories fail.

ROADMAP 28.31 fix wave 2: ``npm audit --audit-level=high`` ran in CI with
``|| true``, so a vulnerable frontend dependency blocked nothing.  This makes
it a gate with the same escape hatch the Python side has
(``.pip-audit-ignore.yml``): a reviewed exception file,
``frontend/.npm-audit-ignore.yml``::

    advisories:
      - id: GHSA-xxxx-xxxx-xxxx
        reason: "why it does not apply here, or why it cannot be fixed yet"
        expires: 2027-03-01

Every entry needs all three.  ``expires`` is mandatory and at most
``MAX_DAYS`` (90) days ahead, and an entry past its date fails the gate: an
exception is re-checked at least once a quarter instead of outliving the
reason for it.

What is checked: every advisory npm reports at ``high`` or ``critical``,
by its GitHub advisory id (the GHSA-... in the advisory URL).  An advisory
the ignore file lists, with a valid entry, is reported and skipped; any
other one fails.  An entry that matches nothing any more is reported so it
can be removed (it does not fail).

Usage:
  python3 scripts/check_npm_audit.py                 # runs npm audit in frontend/
  python3 scripts/check_npm_audit.py --report FILE   # reads a saved npm audit --json
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import shutil
import subprocess  # nosec B404  # runs npm audit, fixed argv, no shell
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

REPO = Path(__file__).resolve().parent.parent
DEFAULT_DIR = "frontend"
IGNORE_NAME = ".npm-audit-ignore.yml"
GATING = ("high", "critical")
MAX_DAYS = 90
GHSA_RE = re.compile(r"GHSA(?:-[0-9a-z]{4}){3}", re.IGNORECASE)


def _norm(vid: str) -> str:
    """A GHSA id in its canonical spelling (GHSA-xxxx-xxxx-xxxx)."""
    return "GHSA" + vid[4:].lower() if vid.upper().startswith("GHSA") else vid


def _entry_problem(entry: dict, vid: str, today: _dt.date) -> Optional[str]:
    """Why one ignore entry is not valid, or None."""
    if not str(entry.get("reason") or "").strip():
        return f"{vid} has no reason -- every ignore must say why"
    expires = entry.get("expires")
    if expires is None:
        return f"{vid} has no expires date (at most {MAX_DAYS} days ahead)"
    if isinstance(expires, str):
        try:
            expires = _dt.date.fromisoformat(expires)
        except ValueError:
            return f"{vid} has an unreadable expires date"
    if not isinstance(expires, _dt.date):
        return f"{vid} has an unreadable expires date"
    if expires < today:
        return (
            f"the ignore for {vid} expired on {expires}; re-check it and remove"
            " it or renew it with a new reason"
        )
    if expires > today + _dt.timedelta(days=MAX_DAYS):
        return (
            f"{vid} expires {expires}, more than {MAX_DAYS} days ahead;"
            " set a date no later than"
            f" {today + _dt.timedelta(days=MAX_DAYS)}"
        )
    return None


def load_ignores(
    path: Path, today: Optional[_dt.date] = None
) -> Tuple[Dict[str, str], List[str]]:
    """``({advisory id: reason}, problems)`` from the ignore file (absent = none)."""
    if not path.is_file():
        return {}, []
    import yaml  # pylint: disable=import-outside-toplevel

    today = today or _dt.date.today()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    ids: Dict[str, str] = {}
    problems: List[str] = []
    for entry in data.get("advisories") or []:
        entry = entry or {}
        vid = _norm(str(entry.get("id") or "").strip())
        if not GHSA_RE.fullmatch(vid):
            problems.append(
                f"{path.name}: an entry has no GHSA-... id ({vid or 'empty'})"
            )
            continue
        problem = _entry_problem(entry, vid, today)
        if problem:
            problems.append(f"{path.name}: {problem}")
            continue
        ids[vid] = str(entry["reason"]).strip()
    return ids, problems


def advisories(report: dict) -> Dict[str, Tuple[str, str, str]]:
    """``{GHSA id: (severity, package, title)}`` at a gating severity."""
    found: Dict[str, Tuple[str, str, str]] = {}
    for name, vuln in (report.get("vulnerabilities") or {}).items():
        for via in vuln.get("via") or []:
            advisory = _gating_advisory(name, via)
            if advisory:
                found.setdefault(advisory[0], advisory[1])
    return found


def _gating_advisory(name: str, via) -> Optional[Tuple[str, Tuple[str, str, str]]]:
    """``(id, (severity, package, title))`` for one ``via`` entry, or None."""
    if not isinstance(via, dict):
        return None  # a package name: its own entry carries the advisory
    severity = str(via.get("severity") or "").lower()
    if severity not in GATING:
        return None
    match = GHSA_RE.search(str(via.get("url") or ""))
    vid = _norm(match.group(0)) if match else f"npm-{via.get('source')}"
    return vid, (severity, str(via.get("name") or name), str(via.get("title") or ""))


def run_npm_audit(directory: Path) -> Optional[dict]:
    """``npm audit --json`` in ``directory``; None when npm is missing."""
    npm = shutil.which("npm")
    if not npm:
        return None
    result = subprocess.run(  # nosec B603  # fixed argv, no shell
        [npm, "audit", "--json"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return json.loads(result.stdout or "{}")
    except ValueError:
        print(result.stdout[-2000:] + result.stderr[-2000:], file=sys.stderr)
        return {"error": "npm audit did not print JSON"}


def evaluate(
    report: dict, ignores: Dict[str, str]
) -> Tuple[List[str], List[str], List[str]]:
    """``(failures, ignored, stale ignore ids)`` for one audit report."""
    found = advisories(report)
    failures, ignored = [], []
    for vid, (severity, package, title) in sorted(found.items()):
        line = f"{vid} ({severity}) in {package}: {title}"
        if vid in ignores:
            ignored.append(f"{line} -- ignored: {ignores[vid]}")
        else:
            failures.append(line)
    stale = sorted(set(ignores) - set(found))
    return failures, ignored, stale


def _report_failures(failures: List[str], ignore_path: Path) -> None:
    print("NPM AUDIT: high / critical advisories in the web UI's dependencies:")
    for line in failures:
        print(f"  - {line}")
    print(
        "To fix it:\n"
        "  1. Run `npm audit` in frontend/ and upgrade the package"
        " (`npm audit fix`, or raise the version in package.json).\n"
        "  2. When no fixed release exists or the advisory cannot apply here,"
        f" add it to {ignore_path.relative_to(REPO)} with a reason and an"
        f" expires date at most {MAX_DAYS} days ahead.\n"
        "  3. Re-run: python3 scripts/check_npm_audit.py"
    )


def main(argv: Optional[List[str]] = None) -> int:
    """Entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--dir", default=DEFAULT_DIR, help="the npm project (default frontend)"
    )
    parser.add_argument(
        "--report", help="a saved `npm audit --json` report to read instead"
    )
    args = parser.parse_args(argv)
    directory = REPO / args.dir
    ignore_path = directory / IGNORE_NAME

    ignores, problems = load_ignores(ignore_path)
    if problems:
        print(f"ERROR: {ignore_path.relative_to(REPO)} needs attention:")
        for line in problems:
            print(f"  - {line}")
        return 1
    if args.report:
        report = json.loads(Path(args.report).read_text(encoding="utf-8") or "{}")
    else:
        report = run_npm_audit(directory)
        if report is None:
            print("ERROR: npm is not installed here, so npm audit did not run.")
            return 1
    if report.get("error"):
        print(f"ERROR: npm audit failed: {report['error']}")
        return 1
    failures, ignored, stale = evaluate(report, ignores)
    for line in ignored:
        print(f"note: {line}")
    for vid in stale:
        print(
            f"note: {vid} is in {IGNORE_NAME} but npm audit no longer reports it; remove it"
        )
    if failures:
        _report_failures(failures, ignore_path)
        return 1
    print("[OK] npm audit: no unreviewed high or critical advisory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
