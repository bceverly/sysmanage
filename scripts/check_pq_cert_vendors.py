#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum certificate vendor watch: is the vendor list still true?

WHY THIS EXISTS
---------------
backend/security/data/pq_certificate_vendors.yaml tells every SysManage
server which vendors issue post-quantum TLS certificates, and the server's
banner recommends a stronger certificate from it.  Vendors announce on their
own calendar, so a list nobody re-reads goes stale.  This fetches every
source the list names and fails, with numbered fix steps, when:

1. a source changed since it was last recorded (a new matching feed entry,
   or a matching line of a page added or removed);
2. an announced target_date passed with the status still "announced";
3. an entry's last_reviewed is more than 90 days old;
4. a source was never recorded, or the file is malformed.

Exit status: 1 on any ERROR, 0 otherwise (warnings included).

Usage::

    python3 scripts/check_pq_cert_vendors.py                 # live (network)
    python3 scripts/check_pq_cert_vendors.py --record        # accept sources as they read now
    python3 scripts/check_pq_cert_vendors.py --offline answers.json --today 2026-12-14

--offline FILE is a JSON object of URL -> page or feed text; a URL not in it
counts as unreachable.  Tests use it; nothing then touches the network.
"""

import argparse
import datetime
import json
import sys
from pathlib import Path

import yaml

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# pylint: disable=wrong-import-position
from os_freshness_core import ERROR, NOTICE, WARNING, Report  # noqa: E402
from pq_cert_vendors_watch import SourceError, changes, snapshot  # noqa: E402

REPO_ROOT = _HERE.parent
VENDORS_FILE = (
    REPO_ROOT / "backend" / "security" / "data" / "pq_certificate_vendors.yaml"
)
STATE_FILE = _HERE / "pq_cert_vendors_state.json"
VENDORS_REL = "sysmanage/backend/security/data/pq_certificate_vendors.yaml"
STATE_REL = "sysmanage/scripts/pq_cert_vendors_state.json"
DOCS_REL = "sysmanage-docs/docs/security/post-quantum.html (and its 13 translations)"
REVIEW_DAYS = 90
USER_AGENT = "Mozilla/5.0 (compatible; sysmanage-pq-cert-vendor-watch)"
TIMEOUT = (10, 30)
RERUN = "Run make pq-cert-vendors in sysmanage/ until it reports no errors."
RECORD = (
    "Run make pq-cert-vendors-record in sysmanage/ to accept every source as it "
    "reads now (it rewrites " + STATE_REL + ")."
)
COMMIT = f"Commit {VENDORS_REL} and {STATE_REL} together."


class Fetcher:
    """HTTP GET with timeouts, or saved answers when offline."""

    def __init__(self, offline=None):
        self.offline = offline
        self.errors = {}
        self._seen = {}

    def text(self, url):
        """The body as text, or None (the reason in ``errors``); each URL
        is fetched once per run, however many entries watch it."""
        if url not in self._seen:
            self._seen[url] = self._get(url)
        return self._seen[url]

    def _get(self, url):
        if self.offline is not None:
            value = self.offline.get(url)
            if value is None:
                self.errors[url] = "not in the offline answers file"
            return value
        import requests  # deferred: offline runs and tests never need it

        try:
            resp = requests.get(
                url, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}
            )
        except requests.RequestException as exc:
            self.errors[url] = str(exc)
            return None
        if resp.status_code != 200:
            self.errors[url] = f"HTTP {resp.status_code}"
            return None
        return resp.text


def load_vendors(path):
    """The vendor entries, checked by the server's own validator."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    # pylint: disable-next=import-outside-toplevel
    from backend.security.pq_cert_vendors import validate

    with open(path, encoding="utf-8") as handle:
        return validate(yaml.safe_load(handle))


def load_state(path):
    """url -> recorded snapshot; empty when the file does not exist yet."""
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle).get("sources", {})
    except FileNotFoundError:
        return {}


def _date(value):
    if isinstance(value, datetime.date):
        return value
    return datetime.date.fromisoformat(str(value))


def _change_text(found):
    parts = []
    if found.get("kind_changed"):
        parts.append("the source changed between feed and page")
    if found["added"]:
        parts.append("new: " + " | ".join(found["added"][:5]))
    if found["removed"]:
        parts.append("gone: " + " | ".join(found["removed"][:5]))
    return "; ".join(parts) or "its content changed"


def _fix_steps(vendor_id, url):
    return [
        f"Open {url} and read what changed (listed above).",
        f"If the vendor's post-quantum status, products or dates changed, edit "
        f"{VENDORS_REL} -> vendors -> {vendor_id} (status, products, target_date, "
        "target_note). If not, change nothing there.",
        f"Set last_reviewed of {vendor_id} to today's date either way.",
        f"If the status changed, update the vendor table in {DOCS_REL}.",
        RECORD,
        RERUN,
        COMMIT,
    ]


def state_key(vendor, source):
    """Where a source's snapshot is recorded: per entry, because two entries
    may watch the same page for different things."""
    return f"{vendor['id']} {source['url']}"


def check_source(vendor, source, current, state, report):
    """Compare one fetched source with what was recorded."""
    url = source["url"]
    recorded = state.get(state_key(vendor, source))
    if recorded is None:
        report.add(
            ERROR,
            f"{vendor['name']}: source never recorded",
            f"{url} is listed for {vendor['id']} but {STATE_REL} has no recorded copy of it.",
            "Ours: a source was added to the vendor list without recording it.",
            [
                f"Open {url} and check the entry for {vendor['id']} is right.",
                RECORD,
                RERUN,
                COMMIT,
            ],
        )
        return
    found = changes(recorded, current)
    if found:
        report.add(
            ERROR,
            f"{vendor['name']}: a watched source changed",
            f"{url} ({source.get('watch', 'watched source')}): {_change_text(found)}.",
            "Nobody's fault: the vendor published something. A person must read it.",
            _fix_steps(vendor["id"], url),
        )


def check_dates(vendor, today, report):
    """An announced date that passed, and an entry left unreviewed."""
    target = vendor.get("target_date")
    if vendor["status"] == "announced" and target and _date(target) < today:
        report.add(
            ERROR,
            f"{vendor['name']}: the announced date passed",
            f"{vendor['id']} has status announced with target_date {target}, which is "
            f"before {today}. Did it ship, slip, or get dropped?",
            "Nobody's fault: the calendar moved on. A person must find out.",
            [
                f"Read the sources of {vendor['id']} in {VENDORS_REL}.",
                "Set status to available (shipped), keep announced with the new "
                "target_date and target_note (slipped), or set none/unknown.",
                f"Set last_reviewed of {vendor['id']} to today's date.",
                f"If the status changed, update the vendor table in {DOCS_REL}.",
                RERUN,
                COMMIT,
            ],
        )
    reviewed = _date(vendor["last_reviewed"])
    if (today - reviewed).days > REVIEW_DAYS:
        report.add(
            ERROR,
            f"{vendor['name']}: not reviewed for {(today - reviewed).days} days",
            f"{vendor['id']} was last reviewed {reviewed}; entries must be re-read at "
            f"least every {REVIEW_DAYS} days even when no source changed.",
            "Ours: a routine review is due.",
            [
                f"Open every source of {vendor['id']} in {VENDORS_REL} and check status, "
                "products and target_date still hold.",
                f"Set last_reviewed of {vendor['id']} to today's date.",
                RERUN,
                COMMIT,
            ],
        )


def _unreachable(vendor, url, reason, report):
    report.add(
        WARNING,
        f"{vendor['name']}: source could not be read",
        f"GET {url} failed: {reason}. It was not compared this week.",
        "Probably nobody's (the site was down or refused automated reads); if it "
        "repeats, the page moved.",
        [
            f"Open {url} in a browser. If it moved, put the new address in {VENDORS_REL} "
            f"-> vendors -> {vendor['id']} -> sources.",
            RECORD,
            RERUN,
            COMMIT,
        ],
    )


def _read(source, fetch):
    """The source's snapshot, or None (the reason in ``fetch.errors``)."""
    text = fetch.text(source["url"])
    if text is None:
        return None
    try:
        return snapshot(source, text)
    except SourceError as exc:
        fetch.errors[source["url"]] = str(exc)
        return None


def _watch_source(vendor, source, run_context, state, new_state, report):
    """Read one source, record it in ``new_state`` and compare it."""
    args, fetch, today = run_context
    key = state_key(vendor, source)
    current = _read(source, fetch)
    if current is None:
        reason = fetch.errors.get(source["url"], "no answer")
        _unreachable(vendor, source["url"], reason, report)
        if key in state:
            new_state[key] = state[key]  # keep it: down once is not gone
        return
    new_state[key] = dict(current, recorded=str(today))
    if not args.record:
        check_source(vendor, source, current, state, report)


def run(args, fetch=None):
    """Run the watch; returns (exit status, Report, new state or None)."""
    report = Report()
    try:
        vendors = load_vendors(args.vendors)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        report.add(
            ERROR,
            "The vendor list could not be read",
            str(exc),
            "Ours: the vendor file is malformed.",
            [
                f"Fix {VENDORS_REL} (the comments at its top describe each field).",
                RERUN,
            ],
        )
        return 1, report, None
    state = load_state(args.state)
    fetch = fetch or Fetcher(_load_offline(args.offline))
    today = (
        datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
    )
    new_state = {}
    for vendor in vendors:
        check_dates(vendor, today, report)
        for source in vendor["sources"]:
            _watch_source(
                vendor, source, (args, fetch, today), state, new_state, report
            )
    listed = {state_key(v, s) for v in vendors for s in v["sources"]}
    for key in sorted(set(state) - listed):
        report.add(
            NOTICE,
            "A recorded source is no longer listed",
            key,
            "Ours: harmless.",
            [RECORD],
        )
    return (1 if report.count(ERROR) else 0), report, new_state


def write_state(path, sources):
    """Write the recorded snapshots, sorted, so diffs stay readable."""
    body = {
        "comment": "Written by scripts/check_pq_cert_vendors.py --record; do not edit by hand.",
        "sources": dict(sorted(sources.items())),
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(body, handle, indent=2, ensure_ascii=True)
        handle.write("\n")


def _load_offline(path):
    if not path:
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def parse_args(argv=None):
    """Command-line options."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--vendors", default=str(VENDORS_FILE))
    parser.add_argument("--state", default=str(STATE_FILE))
    parser.add_argument("--offline", metavar="FILE", help="saved answers (JSON)")
    parser.add_argument(
        "--today", metavar="YYYY-MM-DD", help="pretend today is this date"
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="accept every readable source as it reads now (writes the state file)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    """Entry point."""
    args = parse_args(argv)
    status, report, new_state = run(args)
    print(report.render().replace("OS freshness:", "Vendor watch:"))
    if args.record and new_state is not None:
        write_state(args.state, new_state)
        print(f"\nRecorded {len(new_state)} source(s) in {args.state}.")
        return 1 if report.count(ERROR) else 0
    if status:
        print("\nFAILED: fix the ERROR items above (numbered steps under each).")
    else:
        print(
            "\nOK: every watched source reads as recorded and every entry is current."
        )
    return status


if __name__ == "__main__":
    sys.exit(main())
