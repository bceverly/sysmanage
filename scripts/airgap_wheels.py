#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Windows and macOS wheel sets the air-gap media carry (ROADMAP 28.35).

The agent's Windows MSI and both products' macOS .pkg install their Python
dependencies with pip at install time, from PyPI unless a wheel folder is
there.  The media carry that folder: exactly the files of the release's
requirements-lock.txt that the target's pip would choose, downloaded on the
build host for a platform that is not the build host's.

pip cannot do that from the lock directly: ``pip download --platform``
evaluates environment markers (``sys_platform == 'win32'``) against the
build host, not the target.  So the lock is first cut down here to the
entries whose markers hold on the target (``select``), markers dropped and
both digests kept, and that is what pip downloads, ``--no-deps`` (the lock
is already the whole closure), ``--only-binary=:all:``, ``--require-hashes``.
Every file is then held to both digests by requirements_lock.py's verify.

    airgap_wheels.py download LOCK DEST --target windows-x64 --python 3.12

A locked project with no wheel for the target is reported (``MISSING``
lines, and DEST/MISSING.txt) rather than failing the whole set: on Intel
Macs a few projects publish only their source, which needs build tools the
air-gapped host does not have.
"""

import argparse
import subprocess  # nosec B404  # fixed argv lists, no shell
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import requirements_lock as rl  # noqa: E402  # pylint: disable=wrong-import-position

try:  # pragma: no cover - which one is there depends on the build host
    from packaging.markers import Marker
    from packaging.tags import mac_platforms
except ImportError:  # pragma: no cover
    from pip._vendor.packaging.markers import Marker
    from pip._vendor.packaging.tags import mac_platforms

# The oldest macOS the releases build for (build-targets.yaml: macos 15).
MACOS_FLOOR = (15, 0)

TARGETS = {
    "windows-x64": {"os": "windows", "machine": "AMD64"},
    "windows-arm64": {"os": "windows", "machine": "ARM64"},
    "macos-arm64": {"os": "macos", "machine": "arm64"},
    "macos-x86_64": {"os": "macos", "machine": "x86_64"},
}

_OS = {
    "windows": {"os_name": "nt", "sys_platform": "win32", "platform_system": "Windows"},
    "macos": {
        "os_name": "posix",
        "sys_platform": "darwin",
        "platform_system": "Darwin",
    },
}


def environment(target: str, python: str) -> dict:
    """The marker environment of ``target`` running CPython ``python``."""
    spec = TARGETS[target]
    major_minor = ".".join(python.split(".")[:2])
    env = dict(_OS[spec["os"]])
    env.update(
        {
            "platform_machine": spec["machine"],
            "platform_release": "",
            "platform_version": "",
            "implementation_name": "cpython",
            "implementation_version": python,
            "platform_python_implementation": "CPython",
            "python_version": major_minor,
            "python_full_version": python,
        }
    )
    return env


def select(entries: dict, env: dict) -> dict:
    """The lock entries whose marker holds in ``env`` (all without one)."""
    return {
        key: entry
        for key, entry in entries.items()
        if not entry["marker"] or Marker(entry["marker"]).evaluate(env)
    }


def platform_tags(target: str) -> list:
    """The platform tags the target's pip accepts, most specific first."""
    spec = TARGETS[target]
    if spec["os"] == "windows":
        return ["win_amd64" if spec["machine"] == "AMD64" else "win_arm64"]
    return list(mac_platforms(MACOS_FLOOR, spec["machine"]))


def lock_text(entries: dict) -> str:
    """A marker-free lock of ``entries``, both digests of every file kept."""
    out = []
    for (name, version), entry in sorted(entries.items()):
        hashes = []
        for sha256, sha512 in entry["pairs"]:
            hashes.append(f"    --hash=sha256:{sha256}")
            hashes.append(f"    --hash=sha512:{sha512}")
        out.append(f"{name}=={version} \\\n" + " \\\n".join(hashes))
    return "\n".join(out) + "\n"


def pip_command(lock: Path, dest: Path, target: str, python: str) -> list:
    """The pip download argv for ``lock`` on ``target``."""
    nodot = "".join(python.split(".")[:2])
    argv = [sys.executable, "-m", "pip", "download", "--quiet"]
    argv += ["--disable-pip-version-check", "--no-deps", "--require-hashes"]
    argv += ["--only-binary=:all:", "--implementation", "cp"]
    argv += ["--python-version", ".".join(python.split(".")[:2])]
    for abi in (f"cp{nodot}", "abi3", "none"):
        argv += ["--abi", abi]
    for tag in platform_tags(target):
        argv += ["--platform", tag]
    return argv + ["-d", str(dest), "-r", str(lock)]


def _run(argv) -> bool:
    return subprocess.run(argv, check=False).returncode == 0  # nosec B603


def download(entries: dict, dest: Path, target: str, python: str, run=_run) -> list:
    """Download the target's files of ``entries`` into ``dest``; returns the
    "name==version" of every entry no wheel could be found for.  All at once
    first; when pip refuses (one project without a wheel stops the lot),
    one entry at a time."""
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        whole = Path(work) / "lock.txt"
        whole.write_text(lock_text(entries), encoding="utf-8")
        if run(pip_command(whole, dest, target, python)):
            return []
        missing = []
        for key, entry in sorted(entries.items()):
            one = Path(work) / "one.txt"
            one.write_text(lock_text({key: entry}), encoding="utf-8")
            if not run(pip_command(one, dest, target, python)):
                missing.append(f"{key[0]}=={key[1]}")
        return missing


def _download(args) -> int:
    entries = rl.merged(
        [rl.parse(path.read_text(encoding="utf-8")) for path in args.lock]
    )
    wanted = select(entries, environment(args.target, args.python))
    args.dest.mkdir(parents=True, exist_ok=True)
    (args.dest / "MISSING.txt").unlink(missing_ok=True)
    missing = download(wanted, args.dest, args.target, args.python)
    files = [p for p in args.dest.iterdir() if p.suffix == ".whl"]
    if not files:
        print(f"no wheel downloaded for {args.target}", file=sys.stderr)
        return 1
    problems = rl.verify(entries, args.dest)
    if missing:
        (args.dest / "MISSING.txt").write_text(
            "\n".join(missing) + "\n", encoding="utf-8"
        )
        for item in missing:
            print(f"MISSING {item}")
    for problem in problems:
        print(problem, file=sys.stderr)
    print(f"{args.target}: {len(files)} wheels, {len(missing)} without a wheel")
    return 1 if problems else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    get = commands.add_parser("download", help="the target's wheels of LOCK into DEST")
    get.add_argument("lock", type=Path, nargs="+")
    get.add_argument("dest", type=Path)
    get.add_argument("--target", choices=sorted(TARGETS), required=True)
    get.add_argument(
        "--python", required=True, help="the target's CPython, e.g. 3.12.16"
    )
    return _download(parser.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
