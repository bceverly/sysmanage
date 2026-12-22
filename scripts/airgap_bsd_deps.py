#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Stage the operating-system dependency closure of the air-gap ISO's BSD
packages (ROADMAP 28.35).

scripts/buildAirGapBundle.sh has already put the release's FreeBSD, NetBSD
or OpenBSD packages (packages/, restate/, sysmanage-nginx/) under a platform
folder.  This reads their dependencies, resolves the closure against the
operating system's official package repository (its own metadata, checked
the way pkg(8) / pkg_add(1) check it: see airgap_bsd_match.py), downloads
every package with its checksum verified, and writes, per release and
processor:

    <platform>/deps/<key>/<package files>
    <platform>/deps/<key>/ORDER     "<name> <file> auto|manual" in install
                                    order (dependencies first)
    <platform>/deps/<key>/bootstrap/pkg.pkg(.sig)   FreeBSD: pkg(8) itself

<key> is what the platform's install.sh computes on the host:
<major>-<arch> (FreeBSD, NetBSD) or <release without dot>-<arch> (OpenBSD),
arch as amd64 / aarch64 / riscv64 / powerpc64le.

Prints one line per key for MANIFEST.txt: "<key>\\t<n> packages[; missing
...]".  Usage:

    airgap_bsd_deps.py OS PLATFORM_DIR PRODUCT CACHE_DIR

Environment: BSD_DEP_TARGETS (space-separated keys to limit to),
FREEBSD_PKG_MIRROR, FREEBSD_PKG_BRANCH (quarterly), NETBSD_PKG_MIRROR,
OPENBSD_PKG_MIRROR.
"""

import gzip
import os
import re
import shutil
import subprocess  # nosec B404 - tar for FreeBSD's zstd packages
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable=wrong-import-position
import airgap_bsd_match as m  # noqa: E402
from airgap_bsd_local import LocalRepo, stand_in_pg_major  # noqa: E402

TIMEOUT = 120


def log(msg):
    print(f"[bsd-deps] {msg}", file=sys.stderr)


def fetch(url):
    """Bytes of an https URL."""
    if not url.startswith("https://"):
        raise m.ResolveError(f"refusing a non-https repository URL: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "sysmanage-airgap"})
    # nosemgrep: dynamic-urllib-use-detected -- https only, checked above
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # nosec B310
        return resp.read()


def fetch_cached(cache, url, check):
    """A repository file, from the cache when it still passes ``check``."""
    path = cache / re.sub(r"[^A-Za-z0-9._+-]", "_", url.split("://", 1)[1])
    if path.is_file() and check(path.read_bytes()):
        return path
    data = fetch(url)
    if not check(data):
        raise m.ResolveError(f"{url} does not match the repository's checksum")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def tar_member(path, member):
    """One member of a package, as text (tar reads zstd, gzip and xz)."""
    out = subprocess.run(  # nosec B603 B607
        ["tar", "-xOf", str(path), member],
        capture_output=True,
        check=False,
    )
    if out.returncode != 0:
        return None
    return out.stdout.decode("utf-8", "replace")


def gz_member(path, member):
    """A member near the start of a .tgz package (streamed)."""
    try:
        with tarfile.open(path, "r|gz") as tar:
            for info in tar:
                if info.name.lstrip("./") == member:
                    return tar.extractfile(info).read().decode("utf-8", "replace")
    except (tarfile.TarError, OSError, EOFError):
        return None
    return None


# ---------------------------------------------------------------------------
# Which release / processor each staged package is for
# ---------------------------------------------------------------------------

ARCHES = {"x86_64": "amd64", "arm64": "aarch64"}


def _arch(name):
    return ARCHES.get(name, name)


def freebsd_key(path):
    """(key, roots) of a staged FreeBSD package."""
    name = path.name
    match = re.search(r"-freebsd(\d+)(?:-([a-z0-9_]+))?\.pkg\Z", name) or re.search(
        r"-freebsd-(\d+)\.\d+-([a-z0-9_]+)\.pkg\Z", name
    )
    manifest = tar_member(path, "+MANIFEST")
    roots = m.freebsd_manifest_deps(manifest) if manifest else []
    if match:
        return f"{match.group(1)}-{_arch(match.group(2) or 'amd64')}", roots
    abi = re.match(r'.*"abi":"FreeBSD:(\d+):([a-z0-9_]+)"', manifest or "")
    if abi:
        return f"{abi.group(1)}-{_arch(abi.group(2))}", roots
    return None, roots


def netbsd_key(path):
    """(key, roots, release) of a staged NetBSD package."""
    info = gz_member(path, "+BUILD_INFO") or ""
    contents = gz_member(path, "+CONTENTS") or ""
    ver = re.search(r"^OS_VERSION=(\S+)", info, re.M)
    arch = re.search(r"^MACHINE_ARCH=(\S+)", info, re.M)
    if not (ver and arch):
        return None, [], None
    major = ver.group(1).split(".")[0]
    return (
        f"{major}-{_arch(arch.group(1))}",
        m.plus_contents_deps(contents),
        ver.group(1),
    )


def openbsd_key(path):
    """(key, roots) of a staged OpenBSD package."""
    name = path.name
    match = re.search(r"-openbsd(\d)(\d)(?:-([a-z0-9_]+))?\.tgz\Z", name)
    rel, arch = None, "amd64"
    if match:
        rel, arch = f"{match.group(1)}{match.group(2)}", match.group(3) or "amd64"
    else:
        match = re.search(r"-openbsd-(\d+)\.(\d+)-([a-z0-9_]+)\.tgz\Z", name)
        if match:
            rel, arch = f"{match.group(1)}{match.group(2)}", match.group(3)
    roots = m.plus_contents_deps(gz_member(path, "+CONTENTS") or "")
    return (f"{rel}-{_arch(arch)}" if rel else None), roots


def staged_packages(platform_dir):
    # Not cross/: the stand-ins are dependencies, never roots.
    for sub in ("packages", "restate", "sysmanage-nginx"):
        folder = platform_dir / sub
        if folder.is_dir():
            yield from sorted(
                p for p in folder.iterdir() if p.suffix in (".pkg", ".tgz")
            )


def _key_of(osname, path):
    """(key, roots, release) of one staged package."""
    if osname == "netbsd":
        return netbsd_key(path)
    if osname == "freebsd":
        key, roots = freebsd_key(path)
    else:
        key, roots = openbsd_key(path)
    return key, roots, None


def discover(osname, platform_dir):
    """{key: {"roots": [...], "release": str|None}} for the staged packages."""
    targets = {}
    for path in staged_packages(platform_dir):
        if osname == "freebsd" and path.name.startswith("pkg-"):
            continue  # our own pkg(8) builds for repository-less processors
        key, roots, release = _key_of(osname, path)
        if key is None:
            if roots:
                log(
                    f"{path.name}: release/processor unknown; its dependencies are skipped"
                )
            continue
        target = targets.setdefault(key, {"roots": [], "release": None})
        target["roots"] += [r for r in roots if r not in target["roots"]]
        if release and (path.parent.name == "packages" or not target["release"]):
            target["release"] = release
    return targets


def pg_major(targets):
    """The PostgreSQL major our server packages ask for (any release or
    processor of the OS), so a build that bundles its own client still gets
    the matching server."""
    found = [
        int(pg.group(1))
        for target in targets.values()
        for root in target["roots"]
        for pg in [re.match(r"^postgresql(\d+)-client", root)]
        if pg
    ]
    return str(max(found)) if found else ""


def _pg_server(osname, roots, major):
    for root in roots:
        pg = re.match(r"^postgresql(\d*)-client", root)
        if pg:
            if osname == "freebsd":
                return f"postgresql{pg.group(1)}-server"
            return root.replace("-client", "-server", 1)
    if osname == "openbsd":
        return "postgresql-server-*"
    if not major:
        return None
    return f"postgresql{major}-server" + ("-[0-9]*" if osname == "netbsd" else "")


def extras(osname, product, roots, major=""):
    """Packages installed beside ours, as on Linux: the PostgreSQL server
    (matching the client our server needs) and sudo for the agent."""
    out = []
    if product == "server":
        server = _pg_server(osname, roots, major)
        if server:
            out.append(server)
    elif osname in ("freebsd", "netbsd") and not any(
        r.startswith("sudo") for r in roots
    ):
        out.append("sudo" if osname == "freebsd" else "sudo-[0-9]*")
    if osname == "openbsd":
        out.insert(0, "quirks-*")
    return out


# ---------------------------------------------------------------------------
# Repositories
# ---------------------------------------------------------------------------


class FreeBSDRepo:
    """pkg.freebsd.org/<ABI>/<branch>: signed packagesite.yaml."""

    def __init__(self, key, cache):
        major, arch = key.split("-", 1)
        mirror = os.environ.get("FREEBSD_PKG_MIRROR", "https://pkg.freebsd.org")
        branch = os.environ.get("FREEBSD_PKG_BRANCH", "quarterly")
        self.base = f"{mirror}/FreeBSD:{major}:{arch}/{branch}"
        self.cache = cache
        site = fetch_cached(cache, f"{self.base}/packagesite.pkg", lambda _d: True)
        yaml_text = tar_member(site, "packagesite.yaml")
        sig = subprocess.run(  # nosec B603 B607
            ["tar", "-xOf", str(site), "packagesite.yaml.sig"],
            capture_output=True,
            check=True,
        ).stdout
        pub = tar_member(site, "packagesite.yaml.pub")
        if yaml_text is None or pub is None:
            raise m.ResolveError(f"{self.base}: packagesite.pkg is incomplete")
        m.freebsd_verify_catalog(yaml_text.encode(), sig, pub.encode())
        self.catalog = m.parse_packagesite(yaml_text)

    def lookup(self, spec):
        entry = self.catalog.get(spec)
        return (spec, entry["deps"]) if entry else None

    def download(self, name, dest):
        entry = self.catalog[name]
        path = fetch_cached(
            self.cache,
            f"{self.base}/{entry['path']}",
            lambda d: m.freebsd_sum_matches(d, entry["sum"]),
        )
        target = dest / f"{name}-{entry['version']}.pkg"
        shutil.copyfile(path, target)
        return target.name

    def bootstrap(self, dest):
        """pkg(8) for the base bootstrapper: Latest/pkg.pkg and its .sig."""
        entry = self.catalog["pkg"]
        folder = dest / "bootstrap"
        folder.mkdir(exist_ok=True)
        pkg = fetch_cached(
            self.cache,
            f"{self.base}/Latest/pkg.pkg",
            lambda d: m.freebsd_sum_matches(d, entry["sum"]),
        )
        sig = fetch_cached(
            self.cache, f"{self.base}/Latest/pkg.pkg.sig", lambda d: True
        )
        shutil.copyfile(pkg, folder / "pkg.pkg")
        shutil.copyfile(sig, folder / "pkg.pkg.sig")


class NetBSDRepo:
    """cdn.netbsd.org pkgsrc binaries: pkg_summary + SHA512 (unsigned)."""

    def __init__(self, key, release, cache):
        arch = {"amd64": "x86_64"}.get(key.split("-", 1)[1], key.split("-", 1)[1])
        mirror = os.environ.get("NETBSD_PKG_MIRROR", "https://cdn.netbsd.org")
        self.base = f"{mirror}/pub/pkgsrc/packages/NetBSD/{arch}/{release}"
        self.cache = cache
        sums_bz2 = fetch(f"{self.base}/SHA512.bz2")
        import bz2  # pylint: disable=import-outside-toplevel

        self.sums = m.parse_sha_list(bz2.decompress(sums_bz2).decode())
        want = self.sums.get("pkg_summary.gz")
        summary = fetch_cached(
            cache,
            f"{self.base}/All/pkg_summary.gz",
            lambda d: bool(want) and m.sha_matches(d, want),
        )
        self.catalog = m.parse_pkg_summary(
            gzip.decompress(summary.read_bytes()).decode()
        )

    def lookup(self, spec):
        name = m.netbsd_best(spec, self.catalog)
        return (name, self.catalog[name]["deps"]) if name else None

    def download(self, name, dest):
        entry = self.catalog[name]
        want = self.sums.get(entry["file"])
        if not want:
            raise m.ResolveError(f"{entry['file']} is not in the repository's SHA512")
        path = fetch_cached(
            self.cache,
            f"{self.base}/All/{entry['file']}",
            lambda d: m.sha_matches(d, want),
        )
        shutil.copyfile(path, dest / entry["file"])
        return entry["file"]


class OpenBSDRepo:
    """packages-stable/ then packages/ of a release: signify-signed SHA256."""

    def __init__(self, key, cache):
        rel, arch = key.split("-", 1)
        release = f"{rel[0]}.{rel[1:]}"
        pubkey = m.OPENBSD_PKG_KEYS.get(release)
        if not pubkey:
            raise m.ResolveError(f"no pinned package key for OpenBSD {release}")
        mirror = os.environ.get("OPENBSD_PKG_MIRROR", "https://cdn.openbsd.org")
        # packages/ is per MACHINE_ARCH: aarch64, not the arm64 platform name.
        march = arch
        self.cache = cache
        self.where = {}  # file name -> (base URL, sha256)
        for sub in ("packages", "packages-stable"):
            base = f"{mirror}/pub/OpenBSD/{release}/{sub}/{march}"
            try:
                signed = fetch(f"{base}/SHA256.sig")
            except urllib.error.HTTPError as exc:
                if sub == "packages-stable" and exc.code == 404:
                    continue
                raise
            listing = m.signify_verify(signed, pubkey).decode()
            for fname, digest in m.parse_sha_list(listing).items():
                if fname.endswith(".tgz"):
                    self.where[fname] = (base, digest)
        self.names = [f[:-4] for f in self.where]
        self.deps = {}

    def _get(self, name):
        base, digest = self.where[f"{name}.tgz"]
        return fetch_cached(
            self.cache, f"{base}/{name}.tgz", lambda d: m.sha_matches(d, digest)
        )

    def lookup(self, spec):
        name = m.openbsd_best(spec, self.names)
        if not name:
            return None
        if name not in self.deps:
            self.deps[name] = m.plus_contents_deps(
                gz_member(self._get(name), "+CONTENTS") or ""
            )
        return name, self.deps[name]

    def download(self, name, dest):
        shutil.copyfile(self._get(name), dest / f"{name}.tgz")
        return f"{name}.tgz"


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------


def _official_repo(osname, key, target, cache):
    if osname == "freebsd":
        return FreeBSDRepo(key, cache)
    if osname == "netbsd":
        return NetBSDRepo(key, target["release"], cache)
    return OpenBSDRepo(key, cache)


def open_repo(osname, key, target, cache, platform_dir=None):
    """The OS's repository for the key; where it has none we can use
    (FreeBSD riscv64 / powerpc64le, NetBSD riscv64), the cross-built
    stand-ins on the media (airgap_bsd_local.py), if there are any."""
    try:
        return _official_repo(osname, key, target, cache)
    except (m.ResolveError, urllib.error.URLError, OSError) as exc:
        local = LocalRepo(osname, key, platform_dir) if platform_dir else None
        if not local:
            raise
        log(
            f"{key}: no usable package repository ({exc}); using the cross-built packages"
        )
        return local


def _manual(osname, product, target, repo):
    """The packages installed beside ours (extras()); FreeBSD's agent
    carries its own sudo on the processors served by stand-ins."""
    manual = extras(osname, product, target["roots"], target.get("pg_major", ""))
    if isinstance(repo, LocalRepo) and osname == "freebsd" and product != "server":
        manual = [spec for spec in manual if spec != "sudo"]
    return manual


def stage_target(osname, key, target, product, cache, out):
    """Resolve, download and write ORDER for one key; returns the
    MANIFEST detail."""
    try:
        repo = open_repo(osname, key, target, cache / osname / key, out.parent)
    except (m.ResolveError, urllib.error.URLError, OSError) as exc:
        missing = " ".join(target["roots"])
        log(f"{key}: no usable package repository ({exc})")
        return f"no repository; missing {missing}" if missing else None
    manual = _manual(osname, product, target, repo)
    order, missing = m.closure(manual + target["roots"], repo.lookup)
    if not order and not missing:
        return None
    dest = out / key
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    manual_names = {repo.lookup(spec)[0] for spec in manual if repo.lookup(spec)}
    lines = []
    for name in order:
        fname = repo.download(name, dest)
        lines.append(f"{name} {fname} {'manual' if name in manual_names else 'auto'}\n")
    (dest / "ORDER").write_text("".join(lines), encoding="utf-8")
    if osname == "freebsd":
        repo.bootstrap(dest)
    detail = f"deps/{key}/ ({len(order)} packages)"
    if isinstance(repo, LocalRepo):
        detail += " cross-built"
    if missing:
        log(f"{key}: NOT IN THE REPOSITORY: {' '.join(missing)}")
        detail += f"; missing {' '.join(missing)}"
    log(f"{key}: {len(order)} packages")
    return detail


def main(argv):
    if len(argv) != 5 or argv[1] not in ("freebsd", "netbsd", "openbsd"):
        print(__doc__, file=sys.stderr)
        return 2
    osname, platform_dir, product, cache = (
        argv[1],
        Path(argv[2]),
        argv[3],
        Path(argv[4]),
    )
    only = set(os.environ.get("BSD_DEP_TARGETS", "").split())
    out = platform_dir / "deps"
    status = 0
    targets = discover(osname, platform_dir)
    major = pg_major(targets) or stand_in_pg_major(platform_dir)
    for key, target in sorted(targets.items()):
        target["pg_major"] = major
        if only and key not in only:
            continue
        try:
            detail = stage_target(osname, key, target, product, cache, out)
        except (m.ResolveError, urllib.error.URLError, OSError) as exc:
            log(f"{key}: FAILED: {exc}")
            shutil.rmtree(out / key, ignore_errors=True)
            detail, status = f"failed; missing {' '.join(target['roots'])}", 1
        if detail:
            print(f"{key}\t{detail}")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
