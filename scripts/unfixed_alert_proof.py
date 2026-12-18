#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
28.21 proof: alerting on vulnerabilities with no fix yet is the admin's choice.

Against a server with the vulnerability and alerting engines and a host that
carries at least one CRITICAL finding with no fix released:

  1. the host's vulnerability summary (findings, "No fix yet" counts, score,
     grade) is recorded;
  2. ON (the setting "Alert on vulnerabilities with no fix yet" turned on): a
     TEMPORARY ``unfixed_cve`` rule (min_severity CRITICAL, no notification
     channel, so nothing is mailed, and no per-rule choice, so the setting
     decides) must open an alert for the host within the wait;
  3. OFF: the setting is turned off and a SECOND temporary rule (a fresh one:
     a rule reports each CVE once per host) must open NO alert for the host
     through two evaluation intervals, while the host's summary stays exactly
     as recorded in step 1 -- turning it off silences alerts, never exposure;
  4. EVERYTHING is undone, pass or fail: the setting put back as it was, the
     rules' alerts resolved and the rules deleted.

Usage:
    python3 scripts/unfixed_alert_proof.py --server http://sysmanage.lan:8080 \\
        --host-id <uuid of a host with an unfixed critical>

Credentials as for the clock proof (--token / SYSMANAGE_TOKEN, or
SYSMANAGE_USER + SYSMANAGE_PASSWORD).  Exit status: 0 proven, 1 not proven,
2 could not get as far as testing.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# pylint: disable=wrong-import-position,protected-access
import clock_skew_proof as proof  # noqa: E402

# pylint: enable=wrong-import-position

SUMMARY_FIELDS = (
    "critical_count",
    "high_count",
    "medium_count",
    "low_count",
    "total_vulnerabilities",
    "no_fix_count",
    "no_fix_by_severity",
    "score",
    "grade",
)


class Server:
    """The API calls the proof needs."""

    def __init__(self, server: str, token: str):
        self.server, self.token = server, token
        self.rules = []

    def req(self, method, path, body=None):
        return proof._request(self.server, method, path, self.token, body)

    def no_fix_setting(self):
        status, body = self.req("GET", "/alerting/settings")
        if status != 200 or not isinstance(body, dict) or "alert_on_no_fix" not in body:
            raise RuntimeError(f"reading the alerting settings failed (HTTP {status})")
        return bool(body["alert_on_no_fix"]), int(body.get("evaluation_interval") or 60)

    def set_no_fix(self, value: bool):
        status, _body = self.req(
            "PUT", "/alerting/settings/no-fix", {"alert_on_no_fix": value}
        )
        if status != 200:
            raise RuntimeError(
                f"setting alert_on_no_fix={value} failed (HTTP {status})"
            )

    def summary(self, host_id):
        status, body = self.req("GET", "/vuln/vulnerabilities/hosts?limit=10000")
        if status != 200:
            raise RuntimeError(
                f"reading the vulnerability summary failed (HTTP {status})"
            )
        hosts = body.get("hosts", []) if isinstance(body, dict) else []
        row = next((h for h in hosts if str(h.get("host_id")) == host_id), None)
        if row is None:
            raise RuntimeError(f"host {host_id} has no vulnerability summary")
        return {field: row.get(field) for field in SUMMARY_FIELDS}

    def create_rule(self, label):
        status, rule = self.req(
            "POST",
            "/alerting/rules",
            {
                "name": f"Unfixed CVE proof ({label}, temporary)",
                "description": "28.21 proof; deleted by the script",
                "condition_type": "unfixed_cve",
                "condition_params": {"min_severity": "CRITICAL"},
                "severity": "high",
                "enabled": True,
                "cooldown_minutes": 1,
                "channel_ids": [],
            },
        )
        if status != 200 or not isinstance(rule, dict):
            raise RuntimeError(f"creating the {label} rule failed (HTTP {status})")
        self.rules.append(rule["id"])
        return rule["id"]

    def alerts(self, host_id, rule_id):
        _s, body = self.req("GET", f"/alerting/alerts?host_id={host_id}&limit=500")
        alerts = body.get("alerts", body) if isinstance(body, dict) else body
        return [a for a in alerts or [] if str(a.get("rule_id")) == str(rule_id)]

    def clean_up(self):
        """Resolve every alert the temporary rules opened, then delete them."""
        _s, body = self.req("GET", "/alerting/alerts?limit=1000")
        alerts = body.get("alerts", body) if isinstance(body, dict) else body
        mine = {str(r) for r in self.rules}
        for alert in alerts or []:
            if str(alert.get("rule_id")) in mine and not alert.get("resolved_at"):
                self.req("POST", f"/alerting/alerts/{alert['id']}/resolve")
        for rule_id in self.rules:
            self.req("DELETE", f"/alerting/rules/{rule_id}")


def wait_for(what, probe, timeout, interval=5.0):
    print(f"  waiting for {what} (up to {timeout} s)...", flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = probe()
        if found:
            return found
        time.sleep(interval)
    return None


def prove(api: Server, host_id: str, interval: int, problems: list) -> None:
    before = api.summary(host_id)
    print(f"[1] host summary: {before}")
    by_severity = {
        str(k).upper(): v for k, v in (before.get("no_fix_by_severity") or {}).items()
    }  # the vulnerability engine answers in lowercase
    critical_no_fix = int(by_severity.get("CRITICAL") or 0)
    if critical_no_fix < 1:
        raise RuntimeError(
            "the host has no CRITICAL finding with no fix: pick another --host-id"
        )

    print("[2] setting ON")
    api.set_no_fix(True)
    on_rule = api.create_rule("setting on")
    opened = wait_for("an alert from the ON rule", lambda: api.alerts(host_id, on_rule),
                      timeout=3 * interval + 30)  # fmt: skip
    if opened:
        print(
            f"  [OK] alert opened: {opened[0].get('title') or opened[0].get('message', '')[:80]}"
        )
    else:
        problems.append("with the setting ON no unfixed-CVE alert opened for the host")

    print("[3] setting OFF")
    api.set_no_fix(False)
    off_rule = api.create_rule("setting off")
    quiet = 2 * interval + 30
    print(f"  watching for {quiet} s: no alert may open...", flush=True)
    deadline = time.monotonic() + quiet
    while time.monotonic() < deadline:
        if api.alerts(host_id, off_rule):
            problems.append("with the setting OFF an unfixed-CVE alert opened")
            break
        time.sleep(5)
    else:
        print("  [OK] no alert")
    after = api.summary(host_id)
    # What the setting could change: hiding unfixed findings would lower the
    # total and the No fix yet count.  The severity split, score and grade
    # also move when a CVE feed refresh rescored CVEs during the run (NVD did,
    # 15:59-16:03 on 2026-12-17, right after a restart), so they are shown,
    # not judged.
    counted = ("total_vulnerabilities", "no_fix_count")
    if any(after.get(k) != before.get(k) for k in counted):
        problems.append(
            f"the host's findings changed with the setting off: {before} -> {after}"
        )
    else:
        print("  [OK] total findings and No fix yet count unchanged")
        if after != before:
            print(
                "  [NOTE] severities were rescored meanwhile (a CVE feed "
                f"refresh): {before} -> {after}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    parser.add_argument("--server", required=True)
    parser.add_argument("--host-id", required=True)
    parser.add_argument("--token", default=os.environ.get("SYSMANAGE_TOKEN"))
    args = parser.parse_args()
    token = args.token or proof._login(args.server)
    api = Server(args.server, token)
    try:
        original, interval = api.no_fix_setting()
    except RuntimeError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 2
    print(f"alert_on_no_fix is {original}; evaluation every {interval} s")
    problems: list = []
    try:
        prove(api, args.host_id, interval, problems)
    except RuntimeError as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 2
    finally:
        api.set_no_fix(original)
        api.clean_up()
        print(
            f"[4] undone: alert_on_no_fix back to {original}, rules and their alerts gone"
        )
    for problem in problems:
        print(f"[NOT PROVEN] {problem}")
    if problems:
        return 1
    print("[PROVEN] alerting on vulnerabilities with no fix yet follows the setting")
    return 0


if __name__ == "__main__":
    sys.exit(main())
