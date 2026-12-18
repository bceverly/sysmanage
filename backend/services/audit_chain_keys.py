# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Retired audit chain keys, kept for verification only (ROADMAP 28.5).

The chain key is derived from the server's JWT secret.  Rotating that
secret used to leave every row sealed before the rotation reported as
"sealed by an unknown key".  Now the sealer remembers each key it seals
with in a small keyring file OUTSIDE the database (the server's state
directory, beside its other keys; ``security.audit_chain_keyring`` moves
it), and ``verify_chain`` checks a row sealed under a retired key against
that key.  A retired key is never used to seal or to sign a marker: the
sealer always uses the key of the current secret.

The file holds derived chain keys, never a JWT secret, so it cannot sign a
session.  It is written 0600 by the server user; someone who can write it
AND the database could add a key of their own and forge old seals, so it
deserves the protection of the server's other key files (and is captured
with the server's state by backups).
"""

from __future__ import annotations

import json
import logging
import os
import platform
import tempfile
from typing import Dict, Optional

logger = logging.getLogger(__name__)

KEYRING_NAME = "audit-chain-keys.json"
_STATE_DIRS = {
    "openbsd": "/var/db/sysmanage",
    "windows": "C:/ProgramData/SysManage",
}
_DEFAULT_STATE_DIR = "/var/lib/sysmanage"
# Warn about an unwritable keyring once per process, not every sealing pass.
_warned = {"write": False}
# (path, key id) pairs already in the keyring: the sealer runs every few
# seconds and need not read the file each time.
_remembered: set = set()


def keyring_path() -> str:
    """Where the keyring lives: ``security.audit_chain_keyring``, else the
    server's state directory for this system."""
    try:
        from backend.config import config  # noqa: PLC0415

        configured = (config.get_config().get("security") or {}).get(
            "audit_chain_keyring"
        )
    except Exception:  # pylint: disable=broad-exception-caught
        configured = None
    if configured:
        return str(configured)
    state = _STATE_DIRS.get(platform.system().lower(), _DEFAULT_STATE_DIR)
    return os.path.join(state, KEYRING_NAME)


def load_keyring(path: Optional[str] = None) -> Dict[str, bytes]:
    """``{key id: key}`` of every remembered key; empty when there is none
    or it cannot be read (logged)."""
    target = path or keyring_path()
    try:
        with open(target, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.warning("Cannot read the audit chain keyring %s: %s", target, error)
        return {}
    keys: Dict[str, bytes] = {}
    if not isinstance(data, dict):
        return keys
    for kid, value in (data.get("keys") or {}).items():
        try:
            keys[str(kid)] = bytes.fromhex(str(value))
        except ValueError:
            logger.warning("Audit chain keyring entry %s is not hex; ignored", kid)
    return keys


def _write(target: str, keys: Dict[str, bytes]) -> None:
    directory = os.path.dirname(target) or "."
    body = json.dumps(
        {"keys": {kid: key.hex() for kid, key in sorted(keys.items())}},
        indent=2,
        sort_keys=True,
    )
    handle, temporary = tempfile.mkstemp(prefix=".audit-chain-keys.", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(body + "\n")
        os.chmod(temporary, 0o600)
        # os.replace renames the temporary file over the target: a link at
        # the target is replaced, never followed.
        os.replace(temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def remember(kid: str, key: bytes, path: Optional[str] = None) -> bool:
    """Add the key the sealer is using to the keyring if it is not there.
    True when it was added.  Never raises: a server whose state directory
    is not writable seals as before and logs it once."""
    target = path or keyring_path()
    if (target, kid) in _remembered:
        return False
    keys = load_keyring(target)
    if keys.get(kid) == key:
        _remembered.add((target, kid))
        return False
    keys[kid] = key
    try:
        _write(target, keys)
    except OSError as error:
        if not _warned["write"]:
            _warned["write"] = True
            logger.warning(
                "Cannot write the audit chain keyring %s (%s): rows sealed now "
                "will show as sealed by an unknown key after the JWT secret "
                "is rotated",
                target,
                error,
            )
        return False
    _remembered.add((target, kid))
    logger.info("Audit chain key %s added to the keyring %s", kid, target)
    return True
