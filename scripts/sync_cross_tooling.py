#!/usr/bin/env python3
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Keep the BSD cross-build tooling identical in sysmanage and sysmanage-agent.

WHY
---
Both products ship a private Python for the FreeBSD and NetBSD processors
other than amd64, cross-compiled on Linux by installer/cross (with the CPython
and OpenSSL pins of installer/bsd-python, and the lab script
installer/bsd-lab/runtime-leg.sh); scripts/pinned_cross_refresh.py and
scripts/pinned_python_refresh.py keep those pins current.  Every one of those
files says "Same file in sysmanage and sysmanage-agent", but they live in
two separate git repositories with nothing that notices a divergence.
``sync_supply_chain_tooling.py`` solved the same problem for the supply-chain
gates; this is its twin for these files.

The master copies live in this repository.  Unlike the supply-chain twin, no
part may differ: both repositories are AGPL, so a copy is the master byte for
byte (license header included).  installer/cross is synced as a DIRECTORY:
a file added there is covered without editing this script.  A file that is
only in the copy (a new one written there first) is never deleted; it is
reported, and ``--adopt PATH`` makes it a master copy here.

Usage:
  python3 scripts/sync_cross_tooling.py            # rewrite the copies
  python3 scripts/sync_cross_tooling.py --check    # exit 1 on drift
  python3 scripts/sync_cross_tooling.py --diff     # show the drift
  python3 scripts/sync_cross_tooling.py --adopt installer/cross/NEW.sh
"""

import argparse
import difflib
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIBLINGS = ROOT.parent
TARGETS = ["sysmanage-agent"]
# Every file directly in these directories (build caches excluded).
# installer/macos-wheels: the Intel macOS wheels both releases build
# (ROADMAP 28.35, 2026-12-23).
SHARED_DIRS = ["installer/cross", "installer/macos-wheels"]
SHARED = [
    "installer/bsd-python/build-runtime.sh",
    "installer/bsd-python/pinned-install.sh",
    "installer/bsd-python/decide.py",
    "installer/bsd-python/digests.sh",
    "installer/bsd-python/pins",
    "installer/bsd-lab/runtime-leg.sh",
    "installer/bsd-lab/build-on-lab-host.sh",
    # The version watcher of these pins (and of the bundled Pythons'), which
    # .github/workflows/pinned-python.yml runs in each repository.
    "scripts/pinned_cross_refresh.py",
    "scripts/pinned_python_refresh.py",
    "scripts/pinned_source_refresh.py",
    "tests/test_cross_runtime.py",
    "tests/test_cross_plt_weak.py",
    "tests/test_cross_pkg_tool.py",
    # The OpenBSD cross builds (ROADMAP 28.37): one test for both products.
    "tests/test_openbsd_cross.py",
    # OpenBSD's own clang and lld for Linux, made and stored by one
    # workflow in each repository (its lock, prebuilt/openbsd-llvm.lock,
    # differs once main has stored a toolchain).
    ".github/workflows/openbsd-llvm.yml",
    "tests/test_pinned_cross_refresh.py",
    "tests/test_pinned_python_refresh.py",
    "tests/test_pinned_source_refresh.py",
    # The hash-pinned runtime dependencies and the release's security gate
    # (ROADMAP 28.6 / 28.28, 2026-12-20): one lock tool, one waiter.
    "requirements-lock-tools.txt",
    # The hash-pinned release tools (2026-12-21): the pip wheel the packages
    # ship, copr-cli, and polib / wheel / setuptools.
    "requirements-lock-pip.txt",
    "requirements-copr.txt",
    "requirements-release-tools.txt",
    # The build backends an sdist build may use, hash-pinned for pip's
    # --build-constraint (2026-12-22): derived with --standalone, so one file
    # serves both repositories.
    "requirements-lock-build.txt",
    # Digest pins of the container images the workflows pick by version.
    ".github/image-pins.txt",
    "scripts/pinned_image.sh",
    "tests/test_workflow_pins.py",
    "scripts/requirements_lock.py",
    "scripts/await_security_scans.sh",
    # The release SBOM generator and its pinned tool (28.6).
    "requirements-sbom.txt",
    "scripts/make_sbom.py",
    "tests/test_requirements_lock.py",
    # The weekly re-lock pull request and its rating (28.28, 2026-12-26).
    ".github/workflows/python-lock.yml",
    "scripts/lock_changes.py",
    "tests/test_lock_changes.py",
    # Dependabot's auto-merge, lock refresh and watcher (2026-12-29); the
    # workflows and scripts are synced by sync_supply_chain_tooling.py.
    "tests/test_dependabot_automation.py",
    # The air-gap media's Windows / macOS wheel sets and the Intel macOS
    # wheels' checks (airgap_wheels.py selfbuilt / extend), which both .pkg
    # postinstalls run (2026-12-23).
    "scripts/airgap_wheels.py",
    "tests/test_macos_wheels.py",
    "tests/test_macos_wheels_reuse.py",
    # A macOS runner shortage never holds back a release (2026-12-24): the
    # release's bounded wait, attach-macos-late and ci.yml's reuse job.
    "scripts/release_macos.py",
    "tests/test_release_not_blocked_by_macos.py",
    "tests/test_macos_runner_retries.py",
    "tests/test_release_gate_calls_ci.py",
    # The macOS packages built, signed and notarized on Linux (2026-12-29;
    # the agent's since 2026-12-27): the flat-package writer, the rcodesign
    # steps, the pinned tools and their tests.  Each repository keeps its own
    # installer/macos-linux/build-pkg.sh (its make target and packages).
    "installer/macos-linux/flatpkg.py",
    "installer/macos-linux/sign-linux.sh",
    "installer/macos-linux/tools.sh",
    "installer/macos-linux/bin/pkgbuild",
    "installer/macos-linux/bin/productbuild",
    "tests/test_macos_flatpkg_linux.py",
    "tests/test_macos_pkg_check_subject.py",
]
IGNORED_SUFFIXES = (".pyc", ".pyo", ".swp", "~")


def _listed(base, rel_dir):
    """The shared files directly in ``base/rel_dir``, as repo-relative paths."""
    directory = base / rel_dir
    if not directory.is_dir():
        return []
    return sorted(
        f"{rel_dir}/{path.name}"
        for path in directory.iterdir()
        if path.is_file() and not path.name.endswith(IGNORED_SUFFIXES)
    )


def shared_files(base=ROOT):
    """Every shared file the repository at ``base`` holds."""
    files = []
    for rel_dir in SHARED_DIRS:
        files += _listed(base, rel_dir)
    return files + SHARED


def only_in_copy(repo):
    """Files in a shared directory of ``repo`` that the master lacks."""
    master = set(shared_files(ROOT))
    return [
        rel
        for rel_dir in SHARED_DIRS
        for rel in _listed(SIBLINGS / repo, rel_dir)
        if rel not in master
    ]


def _text(data):
    return data.decode("utf-8", errors="replace").splitlines(keepends=True)


def _apply(args, target, have, want):
    """Show or write one drifted copy; True when it was written."""
    if args.diff:
        sys.stdout.writelines(
            difflib.unified_diff(
                _text(have),
                _text(want),
                fromfile=f"{target} (current)",
                tofile=f"{target} (synced)",
            )
        )
        return False
    if args.check:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(want)
    return True


def _sync_repo(args, repo, drifted, written):
    """Compare (and maybe rewrite) every shared file in one sibling repo."""
    for rel in shared_files(ROOT):
        source = ROOT / rel
        target = SIBLINGS / repo / rel
        want = source.read_bytes()
        have = target.read_bytes() if target.exists() else b""
        if want == have:
            continue
        drifted.append(f"{repo}/{rel}")
        if _apply(args, target, have, want):
            shutil.copymode(source, target)
            written.append(f"{repo}/{rel}")


def sync(args):
    """(drifted, written, extra, skipped) after comparing every copy."""
    drifted, written, extra, skipped = [], [], [], []
    for repo in TARGETS:
        if (SIBLINGS / repo).is_dir():
            _sync_repo(args, repo, drifted, written)
            extra += [f"{repo}/{rel}" for rel in only_in_copy(repo)]
        else:
            skipped.append(repo)  # CI clones one repo; not drift
    return drifted, written, extra, skipped


def adopt(rel, repo=TARGETS[0]):
    """Make a file that only ``repo`` has a master copy here."""
    rel = rel.strip("/")
    if not any(
        rel.startswith(d + "/") and "/" not in rel[len(d) + 1 :] for d in SHARED_DIRS
    ):
        raise ValueError(f"{rel} is not directly in {', '.join(SHARED_DIRS)}")
    source = SIBLINGS / repo / rel
    if not source.is_file():
        raise ValueError(f"{repo}/{rel} does not exist")
    if (ROOT / rel).exists():
        raise ValueError(f"{rel} has a master copy already: edit that one")
    shutil.copy2(source, ROOT / rel)
    return f"sysmanage/{rel}"


def _report(args, drifted, written, extra, skipped):
    """Print what was found; the exit status."""
    for path in written:
        print(f"  synced   {path}")
    for repo in skipped:
        print(f"  skipped  {repo} (not checked out beside this repo)")
    for path in extra:
        print(
            f"  NOT SYNCED  {path}: only in the copy.  When it is finished, make it"
            " a master copy:\n    python3 scripts/sync_cross_tooling.py --adopt "
            + path.split("/", 1)[1],
            file=sys.stderr,
        )
    if (args.check or args.diff) and drifted:
        print(
            "\nOUT OF SYNC: these copies of the shared BSD cross-build tooling do"
            " not match the master\ncopies in sysmanage/:\n"
            + "".join(f"    {path}\n" for path in drifted)
            + "\nThis is not a problem in your code: a master copy was edited"
            " without being copied out\n(or a copy was edited by hand).\n"
            "To fix it:\n"
            "  1. In the sysmanage repo, run:"
            " python3 scripts/sync_cross_tooling.py\n"
            "  2. Commit the updated files in each repo listed above.\n"
            "(Do not edit those copies by hand: the next sync overwrites them.)",
            file=sys.stderr,
        )
        return 1
    if args.check or args.diff:
        print(
            "OK: shared BSD cross-build tooling is in sync across both repos"
            + (f" ({len(extra)} new file(s) only in the copy, above)" if extra else "")
        )
    return 0


def main(argv=None):
    """Entry point; returns the process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="exit 1 on drift")
    parser.add_argument("--diff", action="store_true", help="show the drift")
    parser.add_argument(
        "--adopt",
        action="append",
        default=[],
        metavar="PATH",
        help="copy a file only sysmanage-agent has into this repo, as its master",
    )
    args = parser.parse_args(argv)
    for rel in args.adopt:
        try:
            print(f"  adopted  {adopt(rel)}")
        except ValueError as error:
            print(f"  REFUSED  {error}", file=sys.stderr)
            return 1
    return _report(args, *sync(args))


if __name__ == "__main__":
    sys.exit(main())
