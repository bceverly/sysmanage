# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Install Pro+ engines and plugins from a directory: the air-gap overlay.

An air-gapped server gets its engines on removable media (the Pro+ overlay
bundle, scripts/buildAirGapBundle.sh).  Its installer used to ``cp -R`` the
media's modules over ``/var/lib/sysmanage/modules``: nothing was checked until
the next start, and an OLD overlay silently replaced newer engines (the
signature still verified; nothing compared versions).  This runs every engine
through the same gate as a download -- ``ModuleLoader._extract_module_bundle``:
signature and file hashes in a staging directory, the downgrade floor
(``engine_floor``), the "too new for this server" check, then an atomic swap --
and every plugin through ``verify_plugin_bundle`` plus its floor.  A refused
engine leaves the installed one as it was.

    cd /opt/sysmanage && .venv/bin/python -m backend.licensing.engine_install \\
        /media/overlay/modules

Exit status 1 when anything was refused (the rest is installed), 2 on usage.
"""

import argparse
import hashlib
import logging
import os
import re
import shutil
import sys
import tarfile
import tempfile
from typing import List, Tuple

from backend.licensing import engine_floor
from backend.licensing.module_signature import (
    ModuleSignatureError,
    verify_plugin_bundle,
)

_ENGINE_DIR = re.compile(r"^(?P<code>[a-z0-9_]+)_(?P<py>\d+\.\d+|abi3|3\.x)\Z")
_PLUGIN = re.compile(r"^(?P<code>[a-z0-9_]+)-plugin\.iife\.js\Z")


def _sha512(path: str) -> str:
    digest = hashlib.sha512()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _as_bundle(src_dir: str, work: str) -> str:
    """The engine directory as the ``.tar.gz`` a download would deliver."""
    bundle = os.path.join(work, os.path.basename(src_dir) + ".tar.gz")
    with tarfile.open(bundle, "w:gz") as tar:
        for name in sorted(os.listdir(src_dir)):
            tar.add(os.path.join(src_dir, name), arcname=name)
    return bundle


def install_engine(loader, src_dir: str, code: str, register: bool) -> str:
    """Install one engine directory; its signed version.  Raises on refusal."""
    platform_info = loader._get_platform_info()  # pylint: disable=protected-access
    modules_path = loader._get_modules_path()  # pylint: disable=protected-access
    work = tempfile.mkdtemp(prefix=".engine-install.", dir=modules_path)
    try:
        so_path = loader._extract_module_bundle(  # pylint: disable=protected-access
            _as_bundle(src_dir, work),
            modules_path,
            code,
            platform_info["python_version"],
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if not so_path:
        raise ModuleSignatureError("refused (the reason is logged above)")
    version = engine_floor.manifest_identity(os.path.dirname(so_path))[0] or "?"
    if register:
        loader._save_module_to_cache(  # pylint: disable=protected-access
            module_code=code,
            version=version,
            platform_info=platform_info,
            file_path=so_path,
            file_hash=_sha512(so_path),
        )
    return version


def install_plugin(modules_path: str, src: str, code: str) -> str:
    """Install one plugin bundle; its signed version.  Raises on refusal."""
    final = os.path.join(modules_path, f"{code}-plugin.iife.js")
    verify_plugin_bundle(src, code)
    version, _minimum = engine_floor.check_plugin_file(modules_path, code, src, final)
    handle, temp = tempfile.mkstemp(prefix=f".{code}-plugin.", dir=modules_path)
    os.close(handle)
    try:
        shutil.copyfile(src, temp)
        # Owner read/write, group read, as the rest of the modules directory
        # (0750, the server's user); run as root, the file goes to that user.
        # codeql[py/overly-permissive-file] 0640: the server's user and group only, as the rest of the modules directory
        os.chmod(temp, 0o640)
        engine_floor.match_owner(temp, modules_path)
        os.replace(temp, final)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
    return version or "?"


def _candidates(source: str) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    engines, plugins = [], []
    for name in sorted(os.listdir(source)):
        path = os.path.join(source, name)
        engine = _ENGINE_DIR.match(name)
        plugin = _PLUGIN.match(name)
        if engine and os.path.isdir(path):
            engines.append((engine.group("code"), path))
        elif plugin and os.path.isfile(path):
            plugins.append((plugin.group("code"), path))
    return engines, plugins


def install_all(loader, source: str, register: bool = True) -> List[str]:
    """Install everything under ``source``; the refusals, one line each."""
    engines, plugins = _candidates(source)
    modules_path = loader._get_modules_path()  # pylint: disable=protected-access
    os.makedirs(modules_path, exist_ok=True)
    refused = []
    for code, path in engines:
        try:
            print(f"engine {code} {install_engine(loader, path, code, register)}")
        except Exception as exc:  # pylint: disable=broad-except
            # Signature, downgrade, too new for this server, a broken copy:
            # all mean the installed engine stays, and all are reported.
            refused.append(f"engine {code}: {exc}")
    for code, path in plugins:
        try:
            print(f"plugin {code} {install_plugin(modules_path, path, code)}")
        except ModuleSignatureError as exc:
            refused.append(f"plugin {code}: {exc}")
    if not engines and not plugins:
        refused.append(f"nothing to install in {source}")
    return refused


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.licensing.engine_install",
        description="Verify and install Pro+ engines and plugins from a directory.",
    )
    parser.add_argument("source", help="directory holding <engine>_<py>/ dirs")
    parser.add_argument(
        "--no-register",
        action="store_true",
        help="do not record the engines in the server's module cache table",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if not os.path.isdir(args.source):
        print(f"not a directory: {args.source}", file=sys.stderr)
        return 2
    # pylint: disable-next=import-outside-toplevel
    from backend.licensing.module_loader import module_loader

    refused = install_all(module_loader, args.source, register=not args.no_register)
    for line in refused:
        print(f"REFUSED {line}", file=sys.stderr)
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(_main())
