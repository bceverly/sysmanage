#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OS freshness audit: are we still building for the right OS releases?

WHY THIS EXISTS
---------------
Operating systems ship new releases and retire old ones on their own calendar.
Nothing in CI noticed when OpenBSD 8.0 pushed 7.8 out of support, when a
Fedora went end of life under a Copr chroot, or when openSUSE Leap 16 arrived,
so the build lists drifted until a user found out.  build-targets.yaml is the
one declared list of every package channel; this script compares it with:

1. endoflife.date (per-OS support rule: see build-targets.yaml);
2. the CI workflow matrices of sysmanage and sysmanage-agent, and the docs'
   release lists in sysmanage-docs/data; the cross-build table
   installer/cross/targets (os_freshness_cross.py);
3. the live build services: Fedora Copr, Launchpad, openSUSE Build Service.

Exit status: 1 on any ERROR, 0 otherwise (warnings and notices included).

Usage::

    python3 scripts/check_os_freshness.py                 # live (network)
    python3 scripts/check_os_freshness.py --offline answers.json --today 2026-12-14
    python3 scripts/check_os_freshness.py --no-live       # skip build services

--offline FILE is a JSON object of URL -> saved answer (JSON value, or a
string for text endpoints); a URL not in it counts as unreachable.  Tests use
it; nothing then touches the network.
"""

import argparse
import datetime
import json
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# pylint: disable=wrong-import-position
from os_freshness_core import (  # noqa: E402
    ERROR,
    RERUN_STEP,
    TARGETS_FILE,
    ConfigError,
    Lifecycle,
    Report,
    load_config,
)
from os_freshness_cross import check_cross_targets  # noqa: E402
from os_freshness_lifecycle import check_lifecycle  # noqa: E402
from os_freshness_live import (  # noqa: E402
    check_copr,
    check_launchpad,
    check_obs,
    check_obs_results,
)
from os_freshness_parity import check_docs_processors, check_parity  # noqa: E402
from os_freshness_sources import (  # noqa: E402
    RepoFiles,
    _split_release,
    absent_notices,
    check_docs,
    check_sources,
)

REPO_ROOT = _HERE.parent
EOL_API = "https://endoflife.date/api/{product}.json"
SLUG_MODULE = REPO_ROOT / "backend" / "os_lifecycle" / "os_lifecycle_sources.py"
USER_AGENT = "sysmanage-os-freshness-audit"
TIMEOUT = (10, 30)


class Fetcher:
    """HTTP GET with timeouts, or saved answers when offline."""

    def __init__(self, offline=None):
        self.offline = offline
        self.errors = {}

    def _get(self, url, auth=None):
        if self.offline is not None:
            if url not in self.offline or self.offline[url] is None:
                self.errors[url] = "not in the offline answers file"
                return None
            return self.offline[url]
        import requests  # deferred: offline runs and tests never need it

        try:
            resp = requests.get(
                url, auth=auth, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}
            )
        except requests.RequestException as exc:
            self.errors[url] = str(exc)
            return None
        if resp.status_code != 200:
            self.errors[url] = f"HTTP {resp.status_code}"
            return None
        return resp

    def json(self, url, auth=None):
        """Decoded JSON answer, or None."""
        got = self._get(url, auth)
        if got is None or self.offline is not None:
            return got
        try:
            return got.json()
        except ValueError as exc:
            self.errors[url] = f"not JSON: {exc}"
            return None

    def text(self, url, auth=None):
        """Text answer, or None."""
        got = self._get(url, auth)
        if got is None or self.offline is not None:
            return got if got is None or isinstance(got, str) else json.dumps(got)
        return got.text


def _backend_slugs():
    """endoflife.date slugs from backend/os_lifecycle/os_lifecycle_sources.py."""
    if not SLUG_MODULE.is_file():
        return {}
    # A plain import of the repository's own module (no file-path loading).
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from backend.os_lifecycle import (  # pylint: disable=import-outside-toplevel
        os_lifecycle_sources,
    )

    sources = os_lifecycle_sources.LIFECYCLE_SOURCES
    return sources.get("endoflife.date", {}).get("products", {})


def check_slugs(config, report, slugs=None):
    """build-targets.yaml slugs must agree with the backend's mapping."""
    slugs = _backend_slugs() if slugs is None else slugs
    for os_id, cfg in sorted(config.os.items()):
        mine, theirs = cfg.get("eol_product"), slugs.get(os_id)
        if mine and theirs and mine != theirs:
            report.add(
                ERROR,
                f"endoflife.date slug for {os_id} differs from the backend's",
                f"{TARGETS_FILE} says {mine!r}; sysmanage/backend/os_lifecycle/"
                f"os_lifecycle_sources.py maps {os_id!r} to {theirs!r}.",
                "Ours: two copies of the slug drifted apart.",
                [
                    "Open https://endoflife.date/api/<slug>.json for both and keep the one that answers.",
                    f"Make {TARGETS_FILE} operating_systems -> {os_id} -> eol_product and the "
                    "backend mapping agree.",
                    RERUN_STEP,
                ],
            )


def fetch_lifecycles(config, fetch, report, today):
    """os id -> Lifecycle for every OS with an endoflife.date product, or
    with its releases declared by hand (``cycles:``, for an OS endoflife.date
    does not track: openEuler, Azure Linux)."""
    out = {}
    for os_id, cfg in config.os.items():
        product = cfg.get("eol_product")
        if not product:
            if cfg.get("cycles"):
                out[os_id] = Lifecycle(os_id, cfg, list(cfg["cycles"]), today)
            continue
        url = EOL_API.format(product=product)
        data = fetch.json(url)
        if not isinstance(data, list):
            report.add(
                ERROR,
                f"endoflife.date could not be read for {cfg.get('name', os_id)}",
                f"GET {url} failed: {fetch.errors.get(url, 'unexpected answer')}. "
                f"No end of life check ran for {cfg.get('name', os_id)}.",
                "Probably nobody's (network or endoflife.date down); if it repeats, the "
                "product slug changed.",
                [
                    f"Open {url} in a browser. If it is gone, find the new slug on "
                    f"https://endoflife.date and fix {TARGETS_FILE} operating_systems -> "
                    f"{os_id} -> eol_product.",
                    RERUN_STEP,
                ],
            )
            continue
        out[os_id] = Lifecycle(os_id, cfg, data, today)
    return out


def resolve_codenames(config, lifecycles):
    """Turn codename:<word> targets (Launchpad series) into real cycles."""
    for chan in config.channels:
        for tgt in chan.targets:
            lc = lifecycles.get(tgt.os)
            if lc is not None and tgt.cycle.startswith("codename:"):
                rec = lc.find(tgt.cycle)
                if rec is not None:
                    tgt.cycle = str(rec["cycle"])


def run(args, fetch=None, env=None):
    """Run the audit; returns (exit status, Report)."""
    report = Report()
    try:
        config = load_config(args.targets)
    except (ConfigError, OSError) as exc:
        report.add(
            ERROR,
            "build-targets.yaml could not be read",
            str(exc),
            "Ours: the declaration file is malformed.",
            [f"Fix {TARGETS_FILE} (see the comments at its top).", RERUN_STEP],
        )
        return 1, report
    fetch = fetch or Fetcher(_load_offline(args.offline))
    today = (
        datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
    )
    check_slugs(config, report)
    lifecycles = fetch_lifecycles(config, fetch, report, today)
    resolve_codenames(config, lifecycles)
    check_lifecycle(config, lifecycles, report)
    check_cross_targets(lifecycles, args.server_repo, report)
    try:
        check_parity(config, report)
    except ConfigError as exc:
        report.add(
            ERROR,
            "build-targets.yaml differences could not be read",
            str(exc),
            "Ours: the declaration file is malformed.",
            [
                f"Fix {TARGETS_FILE} -> differences (see the comments above it).",
                RERUN_STEP,
            ],
        )
    files = RepoFiles(
        {"server": args.server_repo, "agent": args.agent_repo, "docs": args.docs_repo}
    )
    check_sources(config, files, report)
    check_docs(config, files, report)
    _docs_processors(config, files, report)
    absent_notices(files, report)
    if not args.no_live:
        check_copr(config, fetch, report)
        check_launchpad(config, fetch, report)
        check_obs(config, fetch, report, env=env)
        check_obs_results(config, fetch, report)
    return (1 if report.count(ERROR) else 0), report


def _docs_processors(config, files, report):
    """downloads.yaml processors against build-targets.yaml (28.25)."""
    rel = (config.docs or {}).get("downloads")
    if not rel:
        return
    downloads = files.load("docs", rel, keep_strings=False)
    if downloads:
        check_docs_processors(config, downloads, _split_release, report)


def _load_offline(path):
    if not path:
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def parse_args(argv=None):
    """Command-line options."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--targets", default=str(REPO_ROOT / "build-targets.yaml"))
    parser.add_argument("--server-repo", default=str(REPO_ROOT))
    parser.add_argument(
        "--agent-repo", default=str(REPO_ROOT.parent / "sysmanage-agent")
    )
    parser.add_argument("--docs-repo", default=str(REPO_ROOT.parent / "sysmanage-docs"))
    parser.add_argument("--offline", metavar="FILE", help="saved API answers (JSON)")
    parser.add_argument(
        "--today", metavar="YYYY-MM-DD", help="pretend today is this date"
    )
    parser.add_argument(
        "--no-live", action="store_true", help="skip Copr/Launchpad/OBS"
    )
    return parser.parse_args(argv)


def main(argv=None):
    """Entry point."""
    status, report = run(parse_args(argv))
    print(report.render())
    if status:
        print("\nFAILED: fix the ERROR items above (numbered steps under each).")
    else:
        print("\nOK: every declared OS release is current.")
    return status


if __name__ == "__main__":
    sys.exit(main())
