# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Cross-build targets check of the OS freshness audit.

The FreeBSD and NetBSD processors other than amd64 are cross-compiled
(installer/cross/targets, the same file in sysmanage and sysmanage-agent),
each leg on one release's base system.  build-targets.yaml does not list
them, so the release checks there never see them: a FreeBSD 14.6 or 15.2,
or a NetBSD 12, could come out and the cross legs would stay on the old
release unnoticed.  This compares the table with the releases the OS rule
in build-targets.yaml requires (endoflife.date):

* a required release no leg of that major builds on -> ERROR
  (FreeBSD: the exact point release, as its amd64 packages are built on
  point releases; NetBSD: the major, as its build-targets.yaml sources
  compare it)
* a required major with no leg at all -> ERROR
"""

import re
from pathlib import Path

from os_freshness_core import ERROR, RERUN_STEP

CROSS_TABLE = "installer/cross/targets"
CROSS_OSES = ("freebsd", "netbsd")
WHOSE_CROSS = (
    "Not a bug in the code. The upstream release calendar moved and the "
    "cross-build table has not caught up; updating it is ours (Bryan's) to do."
)
_TARGET = re.compile(r"^target\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s", re.M)


def cross_targets(repo):
    """{(os, major): {"name", "releases": {release}, "archs": [arch]}} of the
    table in ``repo``; None when the repository has no table."""
    path = Path(repo) / CROSS_TABLE
    if not path.is_file():
        return None
    legs = {}
    for name, arch, os_id, release in _TARGET.findall(path.read_text(encoding="utf-8")):
        leg = legs.setdefault(
            (os_id, release.split(".")[0]),
            {"name": name, "releases": set(), "archs": []},
        )
        leg["releases"].add(release)
        leg["archs"].append(arch)
    return legs


def _covers(releases, cycle):
    """Whether a leg on ``releases`` builds on endoflife.date's ``cycle``
    (a point release such as 15.1, or a major such as 11)."""
    if "." in cycle:
        return cycle in releases
    return any(release.split(".")[0] == cycle for release in releases)


def check_cross_targets(lifecycles, repo, report):
    """Every release the OS rules require has cross legs built on it."""
    legs = cross_targets(repo)
    if legs is None:
        return
    for os_id in CROSS_OSES:
        lc = lifecycles.get(os_id)
        if lc is None:
            continue
        built = [
            r for (o, _), leg in legs.items() if o == os_id for r in leg["releases"]
        ]
        for rec in lc.required(built):
            cycle = str(rec.get("cycle"))
            leg = legs.get((os_id, cycle.split(".")[0]))
            if leg is None:
                _no_major(lc, os_id, rec, legs, report)
            elif not _covers(leg["releases"], cycle):
                _old_release(lc, rec, leg, report)


def _old_release(lc, rec, leg, report):
    cycle = str(rec.get("cycle"))
    built = ", ".join(sorted(leg["releases"]))
    report.add(
        ERROR,
        f"{lc.label(rec)} is out but the cross-built {leg['name']} legs build on {built}",
        f"endoflife.date lists {lc.label(rec)} (released {rec.get('releaseDate')}). "
        f"{CROSS_TABLE} builds {leg['name']} ({', '.join(leg['archs'])}) on {built}. "
        f"The rule for {lc.name} is: {lc.rule_text()}.",
        WHOSE_CROSS,
        [
            (
                f"In {CROSS_TABLE} (sysmanage; then make sync-cross-tooling), move the "
                f"{leg['name']} target and set lines to {cycle}: the RELEASE and TRIPLE "
                "columns, and each set line's URL and digest (the comments at the top "
                "of the file say where the digests come from)."
            ),
            "Keep it the release the amd64 bsd-runtime leg of that major builds on.",
            (
                "Update the release in the bsd-runtime-cross matrix of both repos' "
                ".github/workflows/bsd-runtime.yml."
            ),
            RERUN_STEP,
        ],
    )


def _no_major(lc, os_id, rec, legs, report):
    cycle = str(rec.get("cycle"))
    known = sorted(
        {a for (o, _), leg in legs.items() if o == os_id for a in leg["archs"]}
    )
    report.add(
        ERROR,
        f"{lc.label(rec)} is supported but no cross-built leg builds on it",
        f"endoflife.date lists {lc.label(rec)} (released {rec.get('releaseDate')}). "
        f"{CROSS_TABLE} has no {lc.name} {cycle.split('.')[0]} leg"
        + (f" (the other majors build {', '.join(known)})." if known else "."),
        WHOSE_CROSS,
        [
            f"In {CROSS_TABLE} (sysmanage; then make sync-cross-tooling), add target "
            f"and set lines for {lc.name} {cycle} on each processor it supports.",
            "Add the same legs to the bsd-runtime-cross matrix of both repos' "
            f".github/workflows/bsd-runtime.yml, and to the {lc.name} package job "
            "and the release's \"Check every BSD processor shipped\" list of "
            "their .github/workflows/build-and-release.yml "
            "(tests/test_cross_runtime.py checks they agree).",
            RERUN_STEP,
        ],
    )
