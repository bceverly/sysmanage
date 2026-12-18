#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Every server requirement installs from a prebuilt wheel (2026-12-16).

The Debian/Ubuntu package no longer depends on gcc, python3-dev or libpq-dev:
on amd64 and arm64 every runtime requirement comes from PyPI as a wheel, and
the other processors ship their wheels in the package.  This check keeps it
so.  It asks pip for the wheels of requirements-prod.txt for each supported
Python on each of the two processors, without installing anything; a
requirement with no wheel fails it, named.

It needs network access to PyPI.  Downloads go to a temporary directory on
disk (RUNNER_TEMP in CI, else ~/.cache), never /tmp, and are removed after.

    python3 scripts/check_server_wheels.py [--requirements FILE]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The server's Python floor is 3.11 (installer/python/install-python-linux.sh
# brings 3.11+ where the system's is older); 3.14 is Ubuntu 26.04's.
PYTHONS = ("3.11", "3.12", "3.13", "3.14")
PROCESSORS = ("x86_64", "aarch64")
# Every manylinux level a supported release can load; pip takes any of them.
MANYLINUX = (
    "manylinux2014",
    "manylinux_2_17",
    "manylinux_2_28",
    "manylinux_2_31",
    "manylinux_2_34",
    "manylinux_2_35",
)


def _platform_args(processor):
    args = []
    for tag in MANYLINUX:
        args += ["--platform", f"{tag}_{processor}"]
    return args


def _download(requirements, python, processor, dest):
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--quiet",
        "--disable-pip-version-check",
        "--only-binary=:all:",
        "--implementation",
        "cp",
        "--python-version",
        python,
        "--dest",
        str(dest),
        *_platform_args(processor),
        *requirements,
    ]
    # argv list, no shell; RUNNER_TEMP only picks the download folder.
    return subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args
        cmd, capture_output=True, text=True, check=False
    )


def _requirement_lines(path):
    """The requirement specifiers of a requirements file, comments dropped."""
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = re.sub(r"\s+#.*$", "", raw).strip()
        if line and not line.startswith(("#", "-")):
            lines.append(line)
    return lines


def _missing(lines, python, processor, dest):
    """The requirements with no wheel, tried one at a time (no dependencies)."""
    missing = []
    for line in lines:
        result = _download(["--no-deps", line], python, processor, dest)
        if result.returncode != 0:
            missing.append(line)
    return missing


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--requirements", type=Path, default=ROOT / "requirements-prod.txt"
    )
    args = parser.parse_args(argv)
    base = Path(os.environ.get("RUNNER_TEMP") or Path.home() / ".cache")
    base.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="server-wheels-", dir=base))
    failed = []
    try:
        for processor in PROCESSORS:
            for python in PYTHONS:
                dest = work / f"{processor}-{python}"
                result = _download(
                    ["-r", str(args.requirements)], python, processor, dest
                )
                if result.returncode == 0:
                    count = len(list(dest.iterdir()))
                    print(f"OK   {processor} Python {python}: {count} wheels")
                    continue
                lines = _requirement_lines(args.requirements)
                missing = _missing(lines, python, processor, dest) or [
                    result.stderr.strip().splitlines()[-1]
                ]
                failed.append((processor, python, missing))
                print(f"FAIL {processor} Python {python}: no wheel for {missing}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if failed:
        print(
            "\nThe server package no longer brings a compiler, so every "
            "requirement must come as a wheel.  To fix:\n"
            "  1. move each requirement named above to a release that "
            "publishes wheels for that Python and processor (PyPI's "
            "'Download files' page lists them);\n"
            "  2. or, if none exists, put gcc and python3-dev back in "
            "installer/ubuntu/debian/control Depends and say why there.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
