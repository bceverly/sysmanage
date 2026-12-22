#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Build the NetBSD server package (``sysmanage-VERSION-netbsd.tgz``).

One builder for CI (which runs on Linux, without ``pkg_create``) and for
``make installer-netbsd``, written the way the agent's is
(sysmanage-agent installer/netbsd/make_package.py), because the old
Makefile recipe had every defect the agent package had (2026-11-30):

* ``+CONTENTS`` was put through ``sort`` and had no ``@name`` or ``@cwd``,
  so ``pkg_add`` refused the archive ("misordered package") or would have
  put the files under /usr/pkg/usr/pkg;
* ``+INSTALL`` read only ``$STAGE``, which ``pkg_add`` does not set (it
  passes the stage as the second argument), so no step ran;
* it pip-installed requirements.txt on the target, compiling pydantic-core
  and cryptography from source.

Here ``+CONTENTS`` is the FIRST member, then the other ``+`` files, then
the payload in exactly the order ``+CONTENTS`` lists it.  The payload
carries the server's own Python (``--runtime``, made by
``installer/bsd-python/build-runtime.sh``) under ``lib/sysmanage/python``:
pkgsrc's Python links OpenSSL 3.0, which cannot negotiate post-quantum key
exchange (ROADMAP 28.18).  That runtime carries every Python dependency;
the package depends on the pkgsrc libraries it was built against (libpq,
libjpeg: SYSMANAGE-OS-PACKAGES in the runtime) and nginx.
"""

import argparse
import io
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PREFIX = "/usr/pkg"
METADATA = ("+CONTENTS", "+COMMENT", "+DESC", "+INSTALL", "+BUILD_INFO")

# The runtime archive's members, as build-runtime.sh writes them (rooted at
# /, without the leading slash).
RUNTIME_MEMBER_PREFIX = "usr/pkg/lib/sysmanage/python/"
RUNTIME = Path("lib") / "sysmanage" / "python"

# pkgsrc packages the server needs beyond the runtime's own libraries.
# PostgreSQL's server is left out on purpose: the database may be on
# another host.
DEPENDS = ("nginx-[0-9]*",)

# NetBSD riscv64 (11.0 and later): pkgsrc's binaries come with no checksum
# list, so the air-gap media cannot carry its nginx; the release cross-builds
# sysmanage-nginx for it (installer/nginx-pq/build-nginx-cross.sh; decided
# 2026-12-22), which serves the same conf.d site.  Either one satisfies the
# dependency there (pkg_install's csh-style alternatives).
NGINX_EITHER = "{nginx,sysmanage-nginx}-[0-9]*"
NGINX_EITHER_ARCHS = ("riscv64",)


def nginx_depends(machine_arch: str = "") -> tuple:
    """The nginx dependency for a package built for ``machine_arch``."""
    if machine_arch in NGINX_EITHER_ARCHS:
        return (NGINX_EITHER,)
    return DEPENDS


IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", "htmlcov", ".pytest_cache", "node_modules"
)


def stage_runtime(root: Path, runtime: Path) -> None:
    """Unpack the private Python (a build-runtime.sh archive) under ``root``.

    Refuses an archive with anything outside the runtime's own directory
    (or a link out of it), so a wrong archive cannot put files elsewhere in
    /usr/pkg."""
    with tarfile.open(runtime) as tar:
        members = [
            m
            for m in tar.getmembers()
            if m.name.rstrip("/") + "/" != RUNTIME_MEMBER_PREFIX
        ]
        for member in members:
            if not member.name.startswith(
                RUNTIME_MEMBER_PREFIX
            ) or ".." in member.name.split("/"):
                raise ValueError(
                    f"{runtime}: {member.name} is outside {RUNTIME_MEMBER_PREFIX}"
                )
            if not (member.isfile() or member.isdir() or member.issym()):
                raise ValueError(
                    f"{runtime}: {member.name} is not a file, directory or symlink"
                )
            member.name = member.name[len("usr/pkg/") :]
        tar.extractall(root, members=members, filter="data")
    if not (root / RUNTIME / "bin" / "python3.12").is_file():
        raise ValueError(
            f"{runtime}: no bin/python3.12 -- not a build-runtime.sh archive"
        )
    if not (root / RUNTIME / "SYSMANAGE-OS-PACKAGES").is_file():
        raise ValueError(
            f"{runtime}: no SYSMANAGE-OS-PACKAGES -- built by an older build-runtime.sh"
        )


def runtime_depends(root: Path) -> list:
    """``@pkgdep`` patterns for the pkgsrc packages the runtime links."""
    text = (root / RUNTIME / "SYSMANAGE-OS-PACKAGES").read_text(encoding="utf-8")
    return [f"{line.split()[0]}-[0-9]*" for line in text.splitlines() if line.strip()]


def _copy(source: Path, target: Path, mode: int = 0o644) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    target.chmod(mode)


def stage(root: Path, runtime: Path) -> None:
    """Lay the payload out under ``root`` (which stands for /usr/pkg)."""
    lib = root / "lib" / "sysmanage"
    lib.mkdir(parents=True)
    stage_runtime(root, runtime)
    for name in ("backend", "alembic", "config", "scripts"):
        shutil.copytree(REPO / name, lib / name, ignore=IGNORE)
    shutil.copytree(REPO / "frontend" / "dist", lib / "frontend" / "dist")
    shutil.copytree(REPO / "frontend" / "public", lib / "frontend" / "public")
    for name in ("alembic.ini", "requirements.txt"):
        _copy(REPO / name, lib / name)
    _copy(
        HERE / "sysmanage.yaml.example",
        root / "etc" / "sysmanage" / "sysmanage.yaml.example",
    )
    _copy(
        REPO / "installer" / "openbao" / "openbao.hcl", root / "etc/openbao/openbao.hcl"
    )
    examples = root / "share" / "examples"
    _copy(HERE / "sysmanage.rc", examples / "rc.d" / "sysmanage", 0o755)
    _copy(HERE / "openbao.rc", examples / "rc.d" / "openbao", 0o755)
    _copy(
        REPO / "canary" / "service" / "netbsd-sysmanage_canary.rc",
        examples / "rc.d" / "sysmanage_canary",
        0o755,
    )
    _copy(
        HERE / "sysmanage-nginx.conf",
        examples / "sysmanage" / "sysmanage-nginx.conf",
    )
    _copy(
        REPO / "canary" / "sysmanage-canary.yaml.example",
        examples / "sysmanage-canary" / "sysmanage-canary.yaml.example",
    )
    shutil.copytree(
        REPO / "canary" / "sysmanage_canary",
        root / "lib" / "sysmanage-canary" / "sysmanage_canary",
        ignore=IGNORE,
    )
    _copy(REPO / "canary/bin/sysmanage-canary", root / "bin/sysmanage-canary", 0o755)
    _copy(REPO / "scripts/sysmanage-migrate", root / "bin/sysmanage-migrate", 0o755)
    # "Restart SysManage now": root's crontab runs it every minute (+INSTALL).
    _copy(
        REPO / "installer/restart-helper/sysmanage-restart-helper.sh",
        root / "sbin/sysmanage-restart-helper",
        0o755,
    )
    for sbom in ("backend-sbom.json", "frontend-sbom.json"):
        if (REPO / "sbom" / sbom).is_file():
            _copy(REPO / "sbom" / sbom, root / "share/doc/sysmanage/sbom" / sbom)


def payload(root: Path) -> list:
    """Every file and symlink under ``root``, relative, in a stable order,
    with forward slashes wherever it is built."""
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() or p.is_symlink()
    )


def contents(version: str, depends: list, files: list) -> str:
    lines = [f"@name sysmanage-{version}"]
    lines += [f"@pkgdep {dep}" for dep in depends]
    lines.append(f"@cwd {PREFIX}")
    lines += files
    return "\n".join(lines) + "\n"


# The processors NetBSD packages are built for, by pkgsrc's MACHINE_ARCH
# (28.25): +BUILD_INFO must name the one the runtime was built on, or
# pkg_add warns that the package is for another platform.
MACHINE_ARCHS = ("x86_64", "aarch64", "riscv64")


def build_info(machine_arch: str = "", os_version: str = "") -> bytes:
    """``+BUILD_INFO`` with MACHINE_ARCH / OS_VERSION replaced when given
    (the checked-in file says x86_64 and NetBSD 10.1)."""
    if machine_arch and machine_arch not in MACHINE_ARCHS:
        raise ValueError(
            f"MACHINE_ARCH {machine_arch!r} is not one of {', '.join(MACHINE_ARCHS)}"
        )
    wanted = {"MACHINE_ARCH": machine_arch, "OS_VERSION": os_version}
    lines = []
    for line in (HERE / "+BUILD_INFO").read_text(encoding="utf-8").splitlines():
        key = line.split("=", 1)[0]
        lines.append(f"{key}={wanted[key]}" if wanted.get(key) else line)
    return ("\n".join(lines) + "\n").encode()


def build(
    version: str,
    out_dir: Path,
    runtime: Path,
    machine_arch: str = "",
    os_version: str = "",
) -> Path:
    """The package file; ``machine_arch`` / ``os_version`` describe the
    release and processor the runtime was built on."""
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"sysmanage-{version}-netbsd.tgz"
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "root"
        stage(root, runtime)
        files = payload(root)
        depends = [*runtime_depends(root), *nginx_depends(machine_arch)]
        meta = {"+CONTENTS": contents(version, depends, files).encode()}
        for name in METADATA[1:]:
            meta[name] = (HERE / name).read_bytes()
        meta["+BUILD_INFO"] = build_info(machine_arch, os_version)
        with tarfile.open(target, "w:gz", format=tarfile.PAX_FORMAT) as tar:
            for name in METADATA:
                info = tarfile.TarInfo(name)
                info.size = len(meta[name])
                info.mode = 0o755 if name == "+INSTALL" else 0o644
                tar.addfile(info, io.BytesIO(meta[name]))
            for rel in files:
                tar.add(root / rel, arcname=rel, recursive=False)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", default=str(REPO / "installer" / "dist"))
    parser.add_argument(
        "--runtime",
        required=True,
        help="the private Python archive from installer/bsd-python/build-runtime.sh "
        "(CI's bsd-runtime job, artifact sysmanage-server-python-netbsd10-amd64)",
    )
    # From the environment too: `make installer-netbsd` passes no options.
    parser.add_argument(
        "--machine-arch",
        default=os.environ.get("NETBSD_MACHINE_ARCH", ""),
        help="MACHINE_ARCH for +BUILD_INFO: x86_64 (default), aarch64, riscv64",
    )
    parser.add_argument(
        "--os-version",
        default=os.environ.get("NETBSD_OS_VERSION", ""),
        help="OS_VERSION for +BUILD_INFO (default: the checked-in one, 10.1)",
    )
    args = parser.parse_args()
    print(
        build(
            args.version.lstrip("v"),
            Path(args.out),
            Path(args.runtime),
            machine_arch=args.machine_arch,
            os_version=args.os_version,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
