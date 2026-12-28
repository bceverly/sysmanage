# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""A job that blocks egress must allow every host its data file sends it to.

pq-cert-vendors.yml reads the vendor pages listed in
backend/security/data/pq_certificate_vendors.yaml under Harden-Runner's
block policy (2026-12-27): a vendor added to the file but not to the
job's allowed-endpoints would be refused on the next weekly run, and the
check would report the vendor as unreachable instead of reading it.
"""

import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _allowed(workflow: str, job: str) -> set:
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    harden = next(
        s
        for s in jobs[job]["steps"]
        if "step-security/harden-runner" in s.get("uses", "")
    )
    assert harden["with"]["egress-policy"] == "block"
    return set(harden["with"]["allowed-endpoints"].split())


def _covered(host: str, port: int, allowed: set) -> bool:
    for entry in allowed:
        name, _, want = entry.rpartition(":")
        if int(want) != port:
            continue
        if name == host or (name.startswith("*.") and host.endswith(name[1:])):
            return True
    return False


def test_every_pq_certificate_vendor_page_is_allowed():
    data = (ROOT / "backend/security/data/pq_certificate_vendors.yaml").read_text(
        encoding="utf-8"
    )
    urls = re.findall(r"https?://[^\s\"'<>]+", data)
    assert urls
    allowed = _allowed("pq-cert-vendors.yml", "pq-cert-vendors")
    missing = sorted(
        {
            f"{u.hostname}:{u.port or (443 if u.scheme == 'https' else 80)}"
            for u in map(urlsplit, urls)
            if not _covered(
                u.hostname, u.port or (443 if u.scheme == "https" else 80), allowed
            )
        }
    )
    assert not missing, (
        "Add these to pq-cert-vendors.yml's allowed-endpoints (the Harden-Runner "
        f"step), or the weekly check cannot reach them: {missing}"
    )
