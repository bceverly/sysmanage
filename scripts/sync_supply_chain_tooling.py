#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Keep the shared supply-chain tooling identical in all four repositories.

WHY
---
The supply-chain gates (ROADMAP 28.28) -- hidden characters, opaque content,
the backdoor Semgrep rules and the pinned tool installer -- must behave the
same in sysmanage, sysmanage-agent, sysmanage-professional-plus and
sysmanage-docs, but those are four separate git repositories with nothing
that notices a divergence.  ``sync_i18n_tooling.py`` solved the same problem
for the i18n gates; this is its twin for these files.

The master copies live in this repository.  The ONE part allowed to differ
is the license header (the leading ``#`` comment lines): sysmanage-
professional-plus is PROPRIETARY and must never carry the AGPL header the
other three use.  A copy that does not exist yet takes its header from a file
already in that repository (``scripts/check_license_headers.py``), never from
the master copy.

The per-repo allowlists (``supply-chain-*-allow.txt``) are NOT synced: each
repository lists its own files.

Usage:
  python3 scripts/sync_supply_chain_tooling.py            # rewrite the copies
  python3 scripts/sync_supply_chain_tooling.py --check    # exit 1 on drift
  python3 scripts/sync_supply_chain_tooling.py --diff     # show the drift
"""

import argparse
import difflib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIBLINGS = ROOT.parent
TARGETS = ["sysmanage-agent", "sysmanage-professional-plus", "sysmanage-docs"]
SHARED = [
    "scripts/supply_chain_tree.py",
    "scripts/check_hidden_chars.py",
    "scripts/check_opaque_content.py",
    "scripts/run_backdoor_rules.py",
    "scripts/supply_chain_tools.py",
    ".semgrep/backdoor.yml",
    "requirements-supplychain.txt",
    "supply-chain.mk",
    # ROADMAP 28.31: one semgrep version and one pack list everywhere.
    "requirements-semgrep.txt",
    "scripts/run_semgrep_packs.py",
    "scripts/ci_security_matrix.py",
    "ci-security-matrix.txt",
    # 2026-12-18: no file in any repository may be a malware scan finding.
    "scripts/check_malware_self_match.py",
    # ROADMAP 28.28: Harden-Runner first in every GitHub-hosted Linux job.
    "scripts/check_harden_runner.py",
    # 2026-12-29: green minor/patch Dependabot PRs merge themselves; what
    # needs Bryan goes to one "Dependabot needs you" issue.
    ".github/workflows/dependabot-auto-merge.yml",
    ".github/workflows/dependabot-watch.yml",
    "scripts/dependabot_gate.py",
]
# Shared with only some repositories: a file goes where its tool runs.
# safety scans Python dependency files; sysmanage-docs has none to scan.
SHARED_WITH = {
    "requirements-safety.txt": ("sysmanage-agent", "sysmanage-professional-plus"),
    # ROADMAP 28.34: the cognitive-complexity gate (the docs have no Python
    # product code to gate).
    "scripts/check_cognitive_complexity.py": (
        "sysmanage-agent",
        "sysmanage-professional-plus",
    ),
    # ROADMAP 28.7: this codebase's own semgrep rules and their runner.
    ".semgrep/codebase.yml": ("sysmanage-agent", "sysmanage-professional-plus"),
    "scripts/run_codebase_rules.py": ("sysmanage-agent", "sysmanage-professional-plus"),
    # ROADMAP 28.28: the mypy ratchet (the repositories with a mypy-baseline.txt).
    "scripts/type_ratchet.py": ("sysmanage-agent",),
    # 2026-12-29: the hash-pinned locks remade on Dependabot's pip PRs (the
    # docs' locks need the sibling repositories: `make locks` by hand).
    ".github/workflows/dependabot-lock-refresh.yml": (
        "sysmanage-agent",
        "sysmanage-professional-plus",
    ),
    "scripts/dependabot_refresh.py": (
        "sysmanage-agent",
        "sysmanage-professional-plus",
    ),
}
HEADER_DONOR = "scripts/check_license_headers.py"


def split_header(text):
    """(leading ``#`` comment lines incl. any shebang, the rest)."""
    lines = text.splitlines(keepends=True)
    index = 0
    while index < len(lines) and lines[index].startswith("#"):
        index += 1
    return "".join(lines[:index]), "".join(lines[index:])


def license_lines(header):
    """The header without a shebang line."""
    return "".join(
        line for line in header.splitlines(keepends=True) if not line.startswith("#!")
    )


def render(canonical_text, target_text):
    """The master body wearing the target's own header."""
    target_header, _ = split_header(target_text)
    _, body = split_header(canonical_text)
    return target_header + body


def bootstrap(canonical_text, donor_text):
    """A first copy: the master's shebang (if any), the donor's license."""
    canon_header, body = split_header(canonical_text)
    shebang = canon_header.splitlines(keepends=True)[:1]
    shebang = shebang if shebang and shebang[0].startswith("#!") else []
    donor_header, _ = split_header(donor_text)
    return "".join(shebang) + license_lines(donor_header) + body


def wanted(repo, rel):
    """(target path, wanted text) or (target path, None) when no donor."""
    canon = (ROOT / rel).read_text(encoding="utf-8")
    target = SIBLINGS / repo / rel
    if target.exists():
        return target, render(canon, target.read_text(encoding="utf-8"))
    donor = SIBLINGS / repo / HEADER_DONOR
    if not donor.exists():
        return target, None
    return target, bootstrap(canon, donor.read_text(encoding="utf-8"))


def _apply(args, target, have, want):
    """Show or write one drifted copy; True when it was written."""
    if args.diff:
        sys.stdout.writelines(
            difflib.unified_diff(
                have.splitlines(keepends=True),
                want.splitlines(keepends=True),
                fromfile=f"{target} (current)",
                tofile=f"{target} (synced)",
            )
        )
        return False
    if args.check:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(want, encoding="utf-8")
    return True


def shared_files(repo):
    """The shared files that ``repo`` must carry."""
    return SHARED + [rel for rel, repos in SHARED_WITH.items() if repo in repos]


def _sync_repo(args, repo, drifted, written, missing):
    """Compare (and maybe rewrite) every shared file in one sibling repo."""
    for rel in shared_files(repo):
        target, want = wanted(repo, rel)
        if want is None:
            missing.append(f"{repo}/{HEADER_DONOR}")
            continue
        have = target.read_text(encoding="utf-8") if target.exists() else ""
        if want == have:
            continue
        drifted.append(f"{repo}/{rel}")
        if _apply(args, target, have, want):
            written.append(f"{repo}/{rel}")


def sync(args):
    """(drifted, written, missing, skipped) after comparing every copy."""
    drifted, written, missing, skipped = [], [], [], []
    for repo in TARGETS:
        if (SIBLINGS / repo).is_dir():
            _sync_repo(args, repo, drifted, written, missing)
        else:
            skipped.append(repo)  # CI clones one repo; not drift
    return drifted, written, missing, skipped


def main(argv=None):
    """Entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="exit 1 on drift")
    parser.add_argument("--diff", action="store_true", help="show the drift")
    args = parser.parse_args(argv)
    drifted, written, missing, skipped = sync(args)
    for path in missing:
        print(f"  MISSING  {path} (needed for the license header)", file=sys.stderr)
    for path in written:
        print(f"  synced   {path}")
    for repo in skipped:
        print(f"  skipped  {repo} (not checked out beside this repo)")
    if (args.check or args.diff) and drifted:
        print(
            "\nOUT OF SYNC: these copies of the shared supply-chain tooling do"
            " not match the master\ncopies in sysmanage/:\n"
            + "".join(f"    {path}\n" for path in drifted)
            + "\nThis is not a problem in your code: a master copy was edited"
            " without being copied out\n(or a copy was edited by hand).\n"
            "To fix it:\n"
            "  1. In the sysmanage repo, run:"
            " python3 scripts/sync_supply_chain_tooling.py\n"
            "  2. Commit the updated files in each repo listed above.\n"
            "(Do not edit those copies by hand: the next sync overwrites them.)",
            file=sys.stderr,
        )
        return 1
    if args.check or args.diff:
        print("OK: shared supply-chain tooling is in sync across all repos")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
