#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Write +COMPACT_MANIFEST and +MANIFEST for the FreeBSD server package.

The release builds the FreeBSD .pkg on a Linux runner with bsdtar, so it
cannot run FreeBSD's ``pkg create``; it writes the manifests itself.  Until
2026-11-05 a hand-kept +MANIFEST did that, and the package could not work
on a current FreeBSD (the same defects the agent package had):

  * no ``files`` section -- ``pkg`` registers and extracts only the files
    the manifest lists, so the package installed nothing;
  * Python 3.11 dependencies (``py311-*``) -- FreeBSD's repository builds
    these modules for Python 3.12 only, so the install stopped at
    "Missing dependency";
  * a post-install that pip-installed requirements.txt into a venv, which
    on FreeBSD means compiling pydantic-core and cryptography from source.

This script lists every staged file with its SHA-256 (``1$<hex>``, a
checksum form ``pkg`` accepts).  Since ROADMAP 28.18 the package carries its
own Python (installer/bsd-python/build-runtime.sh, staged under
/usr/local/lib/sysmanage/python): FreeBSD's Pythons link base OpenSSL 3.0,
which cannot negotiate post-quantum key exchange.  So its dependencies are
the FreeBSD port's RUN_DEPENDS (packaging/freebsd-ports/sysutils/sysmanage/
Makefile) WITHOUT the Python ones -- the port still runs on the ports
collection's Python (decided 2026-12-07) -- plus the OS libraries that
runtime was built against (libpq, libjpeg; decided 2026-12-07), which
build-runtime.sh records in the runtime itself (SYSMANAGE-OS-PACKAGES).
The archive must be packed with
ABSOLUTE member paths (``bsdtar -P -s ',^usr,/usr,'``): ``pkg`` matches
archive entries to the manifest by full path, and a relative ``usr/...``
entry matches nothing.

Usage: build_pkg_manifest.py <staging dir> <version>
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT_MAKEFILE = (
    HERE.parent.parent / "packaging/freebsd-ports/sysutils/sysmanage/Makefile"
)

# The private Python's interpreter: a package without it would install a
# server that cannot start.
RUNTIME_PYTHON = "/usr/local/lib/sysmanage/python/bin/python3.12"
# The OS packages that runtime was built against, as build-runtime.sh
# records them (RUNTIME_DEPENDS).
RUNTIME_OS_PACKAGES = "/usr/local/lib/sysmanage/python/SYSMANAGE-OS-PACKAGES"

# Files that need something other than 0644 / 0755.
PERMS = {"/usr/local/etc/openbao/openbao.hcl": "0640"}

COMMON = {
    "name": "sysmanage",
    "origin": "sysutils/sysmanage",
    "comment": "Centralized system management server with web-based interface",
    "arch": "FreeBSD:*:amd64",
    "maintainer": "bryan@theeverlys.com",
    "prefix": "/usr/local",
    "www": "https://sysmanage.org",
}

DEP = re.compile(
    r"^\s*(\$\{PYTHON_PKGNAMEPREFIX\})?([A-Za-z0-9._-]+)>[^:]*:([a-z0-9-]+/[A-Za-z0-9._-]+)"
)


def port_deps() -> dict:
    """The port's non-Python RUN_DEPENDS as binary package names and origins
    (the private runtime replaces its ${PYTHON_PKGNAMEPREFIX} ones)."""
    text = PORT_MAKEFILE.read_text(encoding="utf-8")
    block = text[text.index("RUN_DEPENDS=") :].split("\n\n", 1)[0]
    deps = {}
    for line in block.replace("RUN_DEPENDS=", " ").splitlines():
        match = DEP.match(line)
        if match and not match.group(1):
            deps[match.group(2)] = match.group(3).split("@")[0]
    return deps


def runtime_deps(path: Path) -> dict:
    """The OS packages the private runtime was built against: one
    ``NAME ORIGIN`` per line (``pkg query '%n %o'``)."""
    deps = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            name, origin = line.split()
            deps[name] = origin
    return deps


def file_entries(staging: Path) -> dict:
    """Every staged file, keyed by its installed path."""
    entries = {}
    for path in sorted((staging / "usr").rglob("*")):
        if not path.is_file():
            continue
        installed = "/" + str(path.relative_to(staging))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        perm = PERMS.get(installed) or ("0755" if os.access(path, os.X_OK) else "0644")
        # pkg extracts each file with the mode the ARCHIVE carries, so make
        # the staged file match what the manifest says.
        path.chmod(int(perm, 8))
        entries[installed] = {
            "sum": f"1${digest}",
            "uname": "root",
            "gname": "wheel",
            "perm": perm,
        }
    return entries


# Directories every FreeBSD system already has (hier(7) / BSD.local.dist),
# or that nginx's package owns; the package never claims them, so
# deinstalling it never tries to remove them.
SYSTEM_DIRS = frozenset(
    {
        "/usr",
        "/usr/local",
        "/usr/local/bin",
        "/usr/local/etc",
        "/usr/local/etc/nginx",
        "/usr/local/etc/rc.d",
        "/usr/local/lib",
        "/usr/local/sbin",
        "/usr/local/share",
        "/usr/local/share/doc",
    }
)


def directory_entries(staging: Path) -> dict:
    """Every staged directory the package creates, keyed by its installed
    path.  Without them pkg printed "Directory ... not specified in the
    manifest, skipping" for each one (1,482 lines on a fresh FreeBSD 14.4,
    lab 2026-12-07; the agent package had the same, fixed 2026-12-04)."""
    entries = {}
    for path in sorted((staging / "usr").rglob("*")):
        installed = "/" + str(path.relative_to(staging))
        if path.is_dir() and installed not in SYSTEM_DIRS:
            path.chmod(0o755)
            entries[installed] = {"uname": "root", "gname": "wheel", "perm": "0755"}
    return entries


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__.strip().splitlines()[-1])
        return 2
    staging, version = Path(sys.argv[1]), sys.argv[2]
    files = file_entries(staging)
    if not files:
        print(
            f"ERROR: no files under {staging}/usr -- refusing to build an empty package"
        )
        return 1
    if RUNTIME_PYTHON not in files:
        print(
            f"ERROR: {RUNTIME_PYTHON} is not staged -- unpack the private Python "
            "(installer/bsd-python/build-runtime.sh) into the staging directory first"
        )
        return 1
    if RUNTIME_OS_PACKAGES not in files:
        print(
            f"ERROR: {RUNTIME_OS_PACKAGES} is not staged -- an older runtime archive?"
        )
        return 1
    deps = {
        **port_deps(),
        **runtime_deps(staging / RUNTIME_OS_PACKAGES.lstrip("/")),
    }
    if "nginx" not in deps or not any(n.startswith("postgresql") for n in deps):
        print(f"ERROR: expected nginx and a PostgreSQL client among {sorted(deps)}")
        return 1
    flatsize = sum((staging / path.lstrip("/")).stat().st_size for path in files)
    compact = {**COMMON, "version": version, "flatsize": flatsize}
    full = {
        **compact,
        "desc": "SysManage server: one web console and API for inventory, updates, "
        "security and automation across Linux, Windows, macOS and the BSDs.",
        "categories": ["sysutils", "python", "www"],
        "licenselogic": "single",
        "licenses": ["AGPLv3"],
        "deps": {name: {"origin": origin} for name, origin in deps.items()},
        "files": files,
        "directories": directory_entries(staging),
        "scripts": {
            "post-install": (HERE / "post-install.sh").read_text(encoding="utf-8"),
            "pre-deinstall": "#!/bin/sh\nservice sysmanage stop 2>/dev/null || true\n",
            "post-deinstall": (HERE / "post-deinstall.sh").read_text(encoding="utf-8"),
        },
    }
    (staging / "+COMPACT_MANIFEST").write_text(
        json.dumps(compact, indent=2) + "\n", encoding="utf-8"
    )
    (staging / "+MANIFEST").write_text(
        json.dumps(full, indent=2) + "\n", encoding="utf-8"
    )
    print(f"+MANIFEST: {len(files)} files, {len(deps)} dependencies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
