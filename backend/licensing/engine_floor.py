# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Downgrade protection for Pro+ engines and plugin bundles.

WHY
---
The signature gate (``module_signature``) proves a bundle was made by the
holder of the signing key.  It says nothing about WHICH of the key's bundles
it is: every engine version ever published stays validly signed forever.  So
anyone who can choose what this server downloads -- a compromised license
server, a write key for the bucket behind it, a man in the middle with a
mis-issued certificate, or a stale removable-media overlay -- could serve a
signed OLD engine with a known vulnerability as "latest", and it verified.
The version the license server reports (``X-Module-Version``, the versions
list) is not signed, so the update logic's own "is it newer" test could be
fooled the same way.

WHAT
----
Every engine and plugin this server has run leaves a floor behind, in
``<modules>/.engine-floor.json``:

* ``highest`` -- the newest signed version this server has loaded;
* ``minimum`` -- the newest ``minimum_version`` any signed manifest declared
  (a release can say "nothing older than X is safe").

A bundle whose SIGNED manifest version is below the floor is refused, at
install and at load: the running build stays.  The same version is allowed
(a rebuild).  The floor only rises.

An operator who really wants an older build says so on the server itself::

    sudo -u sysmanage /opt/sysmanage/.venv/bin/python -m \\
        backend.licensing.engine_floor allow <engine> <version>

which permits exactly that version once (never below ``minimum``); loading it
lowers ``highest`` to it.  There is no configuration switch: whoever can
change a setting remotely should not be able to turn this off.

The floor file sits beside the engines, so anyone who can write it can also
replace the engines themselves -- this protects against what the server is
SENT, not against local root.
"""

import argparse
import base64
import json
import logging
import os
import sys
import tempfile
from typing import Dict, Optional, Tuple

from backend.licensing.module_signature import (
    MANIFEST_NAME,
    PLUGIN_SIG_PREFIX,
    ModuleSignatureError,
)

logger = logging.getLogger(__name__)

FLOOR_FILE = ".engine-floor.json"
DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"


class EngineDowngradeError(ModuleSignatureError):
    """A validly signed bundle older than one this server already ran."""


def version_tuple(version) -> Tuple[int, ...]:
    """``"1.0.19"`` -> ``(1, 0, 19)``; a non-numeric part sorts as -1."""
    parts = []
    for part in str(version or "").split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(-1)
    return tuple(parts)


def _newest(*versions) -> Optional[str]:
    present = [str(v) for v in versions if v]
    if not present:
        return None
    return max(present, key=version_tuple)


def plugin_key(module_code: str) -> str:
    """The floor entry of a plugin bundle (engines use their bare code)."""
    return f"plugin:{module_code}"


class FloorPathError(OSError):
    """The floor file would resolve outside the modules directory."""


def _modules_dir(modules_path: str) -> str:
    """The modules directory, absolute with every symlink resolved."""
    return os.path.realpath(os.fspath(modules_path))


def _path(modules_path: str) -> str:
    """The floor file: always ``FLOOR_FILE`` directly inside the modules
    directory.  Raises ``FloorPathError`` when it resolves anywhere else (a
    symlink planted in its place), so it is never read or written there."""
    base = _modules_dir(modules_path)
    target = os.path.realpath(os.path.join(base, FLOOR_FILE))
    if not target.startswith(os.path.join(base, "")) or os.path.dirname(target) != base:
        raise FloorPathError(f"the engine version floor is not inside {base}")
    return target


def load(modules_path: str) -> Dict[str, dict]:
    """The floor table; {} when there is none or it cannot be read."""
    try:
        with open(_path(modules_path), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        # Unreadable is logged, never fatal: a corrupt floor file must not
        # take every engine down.  The next record rewrites it.
        logger.exception(
            "Cannot read the engine version floor %s: %s", modules_path, exc
        )
        return {}
    return data if isinstance(data, dict) else {}


def _save(modules_path: str, table: Dict[str, dict]) -> None:
    """Atomic write (temp file + rename): several workers record at once."""
    target = _path(modules_path)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    handle, temp = tempfile.mkstemp(prefix=".engine-floor.", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(table, out, indent=1, sort_keys=True)
        # Owner read/write, group read: the server's user owns the modules
        # directory (0750); nobody else needs the table.
        # codeql[py/overly-permissive-file] 0640: the server's user and group only, as the rest of the modules directory
        os.chmod(temp, 0o640)
        match_owner(temp, directory)
        os.replace(temp, target)
    except OSError:
        if os.path.exists(temp):
            os.remove(temp)
        raise


def match_owner(path: str, directory: str) -> None:
    """Run as root (the operator's command), hand the file to the server's
    user, who owns the modules directory -- or the server could no longer
    read its own floor."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    stat = os.stat(directory)
    os.chown(path, stat.st_uid, stat.st_gid)


def floor_of(entry: dict) -> Optional[str]:
    """The lowest version an entry still accepts without an operator."""
    return _newest(entry.get("highest"), entry.get("minimum"))


def check(
    modules_path: str,
    key: str,
    version: Optional[str],
    installed: Optional[str] = None,
) -> None:
    """Raise ``EngineDowngradeError`` when ``version`` is below the floor.

    ``version`` must come from the SIGNED manifest.  ``installed`` is the
    version currently on disk (it can only raise the floor).
    """
    entry = load(modules_path).get(key) or {}
    minimum = entry.get("minimum")
    if version and entry.get("allow") == version:
        if minimum and version_tuple(version) < version_tuple(minimum):
            raise EngineDowngradeError(
                f"{key} {version} is below the signed minimum version {minimum}; "
                "an operator cannot allow it"
            )
        return
    floor = _newest(floor_of(entry), installed)
    if floor and version_tuple(version) < version_tuple(floor):
        raise EngineDowngradeError(
            f"{key} {version or '?'} is older than {floor}, which this server "
            "already runs or ran (downgrade refused). To go back on purpose: "
            f"python -m backend.licensing.engine_floor allow {key} {version}"
        )


def record(
    modules_path: str, key: str, version: Optional[str], minimum: Optional[str] = None
) -> None:
    """Note that ``version`` was loaded.  Never raises (logged instead)."""
    if not version:
        return
    try:
        table = load(modules_path)
        entry = dict(table.get(key) or {})
        if entry.get("allow") == version:
            entry["highest"] = version  # the operator's chosen downgrade
            entry.pop("allow", None)
        else:
            entry["highest"] = _newest(entry.get("highest"), version)
        new_minimum = _newest(entry.get("minimum"), minimum)
        if new_minimum:
            entry["minimum"] = new_minimum
        if table.get(key) != entry:
            table[key] = entry
            _save(modules_path, table)
    except OSError as exc:
        logger.exception("Cannot record the %s version floor: %s", key, exc)


def allow(modules_path: str, key: str, version: str) -> None:
    """Permit one older ``version`` of ``key`` (operator only)."""
    table = load(modules_path)
    entry = dict(table.get(key) or {})
    minimum = entry.get("minimum")
    if minimum and version_tuple(version) < version_tuple(minimum):
        raise EngineDowngradeError(
            f"{key} {version} is below the signed minimum version {minimum}"
        )
    entry["allow"] = version
    table[key] = entry
    _save(modules_path, table)


def manifest_identity(module_dir: str) -> Tuple[Optional[str], Optional[str]]:
    """``(version, minimum_version)`` from a bundle directory's manifest.

    Call only on a directory ``verify_module_dir`` accepted (or to raise the
    floor, where an unverified value can only make it stricter)."""
    try:
        with open(os.path.join(module_dir, MANIFEST_NAME), encoding="utf-8") as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return None, None
    if not isinstance(manifest, dict):
        return None, None
    return _str_or_none(manifest.get("version")), _str_or_none(
        manifest.get("minimum_version")
    )


def plugin_identity(path: str) -> Tuple[Optional[str], Optional[str]]:
    """``(version, minimum_version)`` from a plugin bundle's signed trailer."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        marker = b"\n" + PLUGIN_SIG_PREFIX.encode("ascii")
        index = raw.rfind(marker)
        if index < 0:
            return None, None
        envelope = json.loads(base64.b64decode(raw[index + len(marker) :].strip()))
        manifest = json.loads(envelope["manifest"])
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    if not isinstance(manifest, dict):
        return None, None
    return _str_or_none(manifest.get("version")), _str_or_none(
        manifest.get("minimum_version")
    )


def _str_or_none(value) -> Optional[str]:
    return str(value) if value else None


def check_engine_dir(
    modules_path: str, module_code: str, module_dir: str, live_dir: Optional[str] = None
) -> Tuple[Optional[str], Optional[str]]:
    """Floor check for a VERIFIED engine directory; its ``(version, minimum)``.

    ``live_dir`` is the install the bundle would replace (raises the floor).
    A refusal is reported (``note_refusal``) and re-raised."""
    version, minimum = manifest_identity(module_dir)
    installed = manifest_identity(live_dir)[0] if live_dir else None
    try:
        check(modules_path, module_code, version, installed)
    except EngineDowngradeError as exc:
        note_refusal(module_code, version, installed, str(exc))
        raise
    return version, minimum


def check_plugin_file(
    modules_path: str, module_code: str, path: str, live_path: Optional[str] = None
) -> Tuple[Optional[str], Optional[str]]:
    """Floor check for a VERIFIED plugin bundle; its ``(version, minimum)``."""
    key = plugin_key(module_code)
    version, minimum = plugin_identity(path)
    installed = None
    if live_path and os.path.exists(live_path):
        installed = plugin_identity(live_path)[0]
    try:
        check(modules_path, key, version, installed)
    except EngineDowngradeError as exc:
        note_refusal(key, version, installed, str(exc))
        raise
    return version, minimum


_REPORTED: set = set()


def note_refusal(
    key: str, offered: Optional[str], current: Optional[str], detail: str
) -> None:
    """Log, audit and show (the engine update banner) one refused downgrade.

    Once per worker per offered version: the update cycle and the live-swap
    watcher retry, and one refusal should not become hundreds of entries."""
    logger.error("REFUSING Pro+ %s %s: %s", key, offered or "?", detail)
    if (key, offered) in _REPORTED:
        return
    _REPORTED.add((key, offered))
    _show_in_banner(key, offered, current, detail)
    _audit(key, offered, current, detail)


def _show_in_banner(key, offered, current, detail) -> None:
    try:
        # pylint: disable-next=import-outside-toplevel
        from backend.licensing import engine_swap

        engine_swap.record_refusal(key, current, offered, detail)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not record the %s downgrade refusal", key)


def _audit(key, offered, current, detail) -> None:
    try:
        # pylint: disable=import-outside-toplevel
        from sqlalchemy.orm import sessionmaker

        from backend.persistence import db as db_module
        from backend.services.audit_service import (
            ActionType,
            AuditService,
            EntityType,
            Result,
        )

        # pylint: enable=import-outside-toplevel
        with sessionmaker(bind=db_module.get_engine())() as session:
            AuditService.log(
                session,
                ActionType.EXECUTE,
                EntityType.SETTING,
                f"Refused Pro+ {key} {offered or '?'}: older than this server runs",
                result=Result.FAILURE,
                username="system",
                entity_name=key,
                details={
                    "event": "pro_engine_downgrade_refused",
                    "offered_version": offered,
                    "current_version": current,
                    "detail": detail,
                },
            )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Could not audit the %s downgrade refusal", key)


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.licensing.engine_floor",
        description="Show or relax the Pro+ engine downgrade floor.",
    )
    parser.add_argument("--modules-path", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("show")
    allow_cmd = sub.add_parser("allow")
    allow_cmd.add_argument("key", help="engine code, or plugin:<engine>")
    allow_cmd.add_argument("version")
    args = parser.parse_args(argv)
    modules_path = _modules_dir(args.modules_path or _configured_modules_path())
    if not os.path.isdir(modules_path):
        print(f"not a modules directory: {modules_path}", file=sys.stderr)
        return 2
    if args.command == "show":
        print(json.dumps(load(modules_path), indent=1, sort_keys=True))
        return 0
    try:
        allow(modules_path, args.key, args.version)
    except (EngineDowngradeError, FloorPathError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    print(f"{args.key} {args.version} will be accepted once.")
    return 0


def _configured_modules_path() -> str:
    try:
        # pylint: disable-next=import-outside-toplevel
        from backend.config.config import get_config

        return get_config().get("license", {}).get("modules_path", DEFAULT_MODULES_PATH)
    except Exception:  # pylint: disable=broad-except
        return DEFAULT_MODULES_PATH


if __name__ == "__main__":
    sys.exit(_main())
