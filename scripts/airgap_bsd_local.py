#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The cross-built stand-ins the air-gap media carry where the operating
system's repository cannot be used (ROADMAP 28.35, decided 2026-12-22).

FreeBSD riscv64 / powerpc64le have no package repository at all, and NetBSD
11 riscv64's pkgsrc binaries come with no checksum list, so
scripts/airgap_bsd_deps.py cannot resolve their dependencies from the OS.
The release cross-builds what our packages need there instead
(installer/cross/package-cross.sh): sysmanage-nginx, the PostgreSQL server
(sysmanage-postgresqlNN-server) and, for NetBSD's agent, sudo
(sysmanage-sudo).  scripts/buildAirGapBundle.sh stages them in
<platform>/sysmanage-nginx/ and <platform>/cross/, checked against the
release's own .sha256 files; this repository answers lookups from them.

A spec is matched the way the OS matches it (a FreeBSD package name; a
NetBSD pkg_match pattern) against the stand-ins built for the key's release
and processor.  A spec that names the OS's own package is answered by the
stand-in named ``sysmanage-<that name>`` (postgresql18-server by
sysmanage-postgresql18-server, sudo-[0-9]* by sysmanage-sudo-...), which
installs the same files and conflicts with it.
"""

import json
import re
import shutil
import tarfile
from pathlib import Path

import airgap_bsd_match as m

FOLDERS = ("sysmanage-nginx", "cross")
STAND_IN = "sysmanage-"
ARCHES = {"x86_64": "amd64", "arm64": "aarch64"}


def _freebsd_meta(path):
    """(name, version, deps, arch) of a FreeBSD .pkg, or None."""
    try:
        with tarfile.open(path) as tar:
            member = tar.extractfile("+COMPACT_MANIFEST")
            manifest = json.loads(member.read().decode()) if member else None
    except (tarfile.TarError, KeyError, OSError, ValueError):
        return None
    if not manifest:
        return None
    arch = (manifest.get("abi") or manifest.get("arch") or "").split(":")[-1]
    deps = sorted((manifest.get("deps") or {}).keys())
    return manifest["name"], manifest["version"], deps, ARCHES.get(arch, arch)


def _netbsd_meta(path):
    """(name, version, deps, key) of a NetBSD binary package, or None."""
    members = {}
    try:
        with tarfile.open(path, "r:gz") as tar:
            for name in ("+CONTENTS", "+BUILD_INFO"):
                member = tar.extractfile(name)
                members[name] = member.read().decode() if member else ""
    except (tarfile.TarError, KeyError, OSError, EOFError):
        return None
    pkgname = re.search(r"^@name (\S+)", members["+CONTENTS"], re.M)
    ver = re.search(r"^OS_VERSION=(\S+)", members["+BUILD_INFO"], re.M)
    arch = re.search(r"^MACHINE_ARCH=(\S+)", members["+BUILD_INFO"], re.M)
    if not (pkgname and ver and arch):
        return None
    name, version = m.split_pkgname(pkgname.group(1))
    key = f"{ver.group(1).split('.')[0]}-{ARCHES.get(arch.group(1), arch.group(1))}"
    return name, version, m.plus_contents_deps(members["+CONTENTS"]), key


class LocalRepo:
    """The stand-ins staged on the media for one release and processor."""

    def __init__(self, osname, key, platform_dir):
        self.osname = osname
        self.key = key
        self.packages = {}  # package id -> (path, [dependency specs])
        major, arch = key.split("-", 1)
        for folder in FOLDERS:
            base = Path(platform_dir) / folder
            if not base.is_dir():
                continue
            for path in sorted(base.iterdir()):
                self._consider(path, major, arch)

    def _consider(self, path, major, arch):
        if self.osname == "freebsd" and path.suffix == ".pkg":
            meta = _freebsd_meta(path)
            # Built on the oldest major with arch FreeBSD:*:<arch>, so one
            # package serves every major; a major in the name must match.
            named = re.search(r"-freebsd(\d+)-", path.name)
            if meta and meta[3] == arch and (not named or named.group(1) == major):
                # pkg names a package by its name alone (FreeBSDRepo too).
                self.packages[meta[0]] = (path, meta[2])
        elif self.osname == "netbsd" and path.suffix == ".tgz":
            meta = _netbsd_meta(path)
            if meta and meta[3] == self.key:
                self.packages[f"{meta[0]}-{meta[1]}"] = (path, meta[2])

    def __bool__(self):
        return bool(self.packages)

    def _match(self, spec):
        names = list(self.packages)
        if self.osname == "netbsd":
            return m.netbsd_best(spec, names)
        return spec if spec in self.packages else None

    def lookup(self, spec):
        name = self._match(spec) or self._match(STAND_IN + spec)
        return (name, self.packages[name][1]) if name else None

    def download(self, name, dest):
        path = self.packages[name][0]
        shutil.copyfile(path, dest / path.name)
        return path.name

    def bootstrap(self, dest):
        """Nothing: install.sh installs our pkg(8) build from packages/."""
        return dest


def stand_in_pg_major(platform_dir):
    """The PostgreSQL major of the server stand-ins on the media, for when
    no package of ours names a client (every runtime there built libpq in)."""
    found = [
        int(match.group(1))
        for path in sorted((Path(platform_dir) / "cross").glob("*"))
        for match in [re.match(r"sysmanage-postgresql(\d+)-server-", path.name)]
        if match
    ]
    return str(max(found)) if found else ""
