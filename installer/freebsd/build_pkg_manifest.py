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

Two forms, chosen per FreeBSD release by the release job (bundle only where
the OS's own Python cannot do post-quantum key exchange, so the bundling
disappears as old releases leave support):

  * bundled (default): as above, for every FreeBSD major from the one the
    runtime was built on;
  * ``--system-python MAJOR``: that release's own ``python312`` links an
    OpenSSL that can (``pinned_python.py decide`` said "system" in a VM of
    it; FreeBSD 15's base OpenSSL is 3.5), so the dependencies are the
    port's RUN_DEPENDS INCLUDING the Python ones, as the port has them,
    plus python312 and the PostgreSQL client, and the package is marked
    for that major only.

Usage: build_pkg_manifest.py <staging dir> <version> [--system-python MAJOR]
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
# The runtime's own description.  A cross-built runtime (installer/cross)
# links libpq in statically and says so on a "static: libpq ..." line; its
# OS-PACKAGES list is then empty on purpose.
RUNTIME_DESCRIPTION = "/usr/local/lib/sysmanage/python/SYSMANAGE-RUNTIME"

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


# The system-Python form's own additions: the interpreter (the port has it
# through USES=python) and the PostgreSQL client the bundled runtime is
# built against (the port's USES=pgsql).
SYSTEM_DEPS = {
    "python312": "lang/python312",
    "postgresql18-client": "databases/postgresql18-client",
}


def port_deps(python: bool = False) -> dict:
    """The port's RUN_DEPENDS as binary package names and origins: without
    the ${PYTHON_PKGNAMEPREFIX} ones (the private runtime replaces them),
    or, with ``python``, with them as py312-*."""
    text = PORT_MAKEFILE.read_text(encoding="utf-8")
    block = text[text.index("RUN_DEPENDS=") :].split("\n\n", 1)[0]
    deps = {}
    for line in block.replace("RUN_DEPENDS=", " ").splitlines():
        match = DEP.match(line)
        if match and not match.group(1):
            deps[match.group(2)] = match.group(3).split("@")[0]
        elif match and python:
            deps["py312-" + match.group(2)] = match.group(3).split("@")[0]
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


def libpq_is_built_in(staging: Path) -> bool:
    """Whether the staged runtime carries libpq itself (a cross-built
    runtime's ``static: libpq`` line), so no PostgreSQL client package is
    needed for the server to reach its database."""
    path = staging / RUNTIME_DESCRIPTION.lstrip("/")
    if not path.is_file():
        return False
    return any(
        line.startswith("static:") and "libpq" in line
        for line in path.read_text(encoding="utf-8").splitlines()
    )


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
        "/usr/local/etc/cron.d",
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


def _arguments(argv):
    """``(staging, version, system_major)``; system_major is None for the
    bundled form.  Raises ValueError on anything else."""
    if len(argv) == 2:
        return Path(argv[0]), argv[1], None
    if len(argv) == 4 and argv[2] == "--system-python" and argv[3].isdigit():
        return Path(argv[0]), argv[1], argv[3]
    raise ValueError("usage")


def _dependencies(staging: Path, files: dict, system_major):
    """The package's dependencies, or an error message."""
    if system_major:
        if RUNTIME_PYTHON in files:
            return None, (
                f"ERROR: {RUNTIME_PYTHON} is staged but the package uses the "
                "system Python -- stage it without the private Python"
            )
        return {**port_deps(python=True), **SYSTEM_DEPS}, None
    if RUNTIME_PYTHON not in files:
        return None, (
            f"ERROR: {RUNTIME_PYTHON} is not staged -- unpack the private Python "
            "(installer/bsd-python/build-runtime.sh) into the staging directory first"
        )
    if RUNTIME_OS_PACKAGES not in files:
        return None, (
            f"ERROR: {RUNTIME_OS_PACKAGES} is not staged -- an older runtime archive?"
        )
    return {
        **port_deps(),
        **runtime_deps(staging / RUNTIME_OS_PACKAGES.lstrip("/")),
    }, None


# The processors FreeBSD packages are built for, by their pkg ABI names
# (28.25).  The CI leg says which in FREEBSD_ABI_ARCH; amd64 by default.
ABI_ARCHS = ("amd64", "aarch64", "riscv64", "powerpc64le")

# Processors pkg.FreeBSD.org has no package repository for (only base and
# kmods): www/nginx can never be installed there, so the package depends on
# sysmanage-nginx instead, which the release cross-builds for them
# (installer/nginx-pq/build-nginx-cross.sh; decided 2026-12-22) and which
# serves the same site file.
NO_REPOSITORY_ARCHS = ("riscv64", "powerpc64le")
SYSMANAGE_NGINX = {"sysmanage-nginx": "sysutils/sysmanage-nginx"}


def nginx_for(deps: dict, arch: str) -> dict:
    """``deps`` with www/nginx replaced by sysmanage-nginx where ``arch``
    has no package repository."""
    if arch not in NO_REPOSITORY_ARCHS:
        return deps
    out = {name: origin for name, origin in deps.items() if name != "nginx"}
    return {**out, **SYSMANAGE_NGINX}


def abi_arch(environ=None) -> str:
    """The package's processor (FREEBSD_ABI_ARCH); ValueError for one
    FreeBSD packages are not built for."""
    arch = (os.environ if environ is None else environ).get(
        "FREEBSD_ABI_ARCH"
    ) or "amd64"
    if arch not in ABI_ARCHS:
        raise ValueError(
            f"FREEBSD_ABI_ARCH={arch!r} is not one of {', '.join(ABI_ARCHS)}"
        )
    return arch


def main() -> int:
    try:
        staging, version, system_major = _arguments(sys.argv[1:])
    except ValueError:
        print(__doc__.strip().splitlines()[-1])
        return 2
    files = file_entries(staging)
    if not files:
        print(
            f"ERROR: no files under {staging}/usr -- refusing to build an empty package"
        )
        return 1
    deps, error = _dependencies(staging, files, system_major)
    if error:
        print(error)
        return 1
    try:
        arch = abi_arch()
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    deps = nginx_for(deps, arch)
    # The PostgreSQL client package is what gives the server its libpq,
    # unless the runtime links libpq in (the cross-built FreeBSD 14
    # aarch64 / riscv64 / powerpc64le runtimes: the check refused all three
    # on 2026-12-16).  psql itself is only ever run where the PostgreSQL
    # server, which carries it, is installed.
    pg_client = any(n.startswith("postgresql") for n in deps)
    has_nginx = "nginx" in deps or "sysmanage-nginx" in deps
    if not has_nginx or not (
        pg_client or (not system_major and libpq_is_built_in(staging))
    ):
        print(
            f"ERROR: expected nginx (or sysmanage-nginx) and a PostgreSQL client "
            f"(or a runtime with libpq built in) among {sorted(deps)}"
        )
        return 1
    flatsize = sum((staging / path.lstrip("/")).stat().st_size for path in files)
    compact = {**COMMON, "version": version, "flatsize": flatsize}
    # Only that major's repository has a python312 that links OpenSSL 3.5.
    compact["arch"] = f"FreeBSD:{system_major or '*'}:{arch}"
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
    form = f"system Python, FreeBSD {system_major}" if system_major else "bundled"
    print(f"+MANIFEST ({form}): {len(files)} files, {len(deps)} dependencies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
