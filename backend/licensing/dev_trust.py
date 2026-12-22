# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Extra module signing keys a DEVELOPMENT server trusts, by explicit config.

A Pro+ engine built on a developer's machine is signed with a development key
pair (the Pro+ repository's ``scripts/gen_module_signing_key.py --dev``), never
with the production key.  No production server trusts that pair: the anchors
compiled into ``module_signature`` are the production keys only.  A dev server
that should load locally built engines names the pair's public halves in its
own configuration::

    license:
      dev_module_trust_file: /etc/sysmanage/module-signing-dev-trust.json

The file is the JSON the generator writes (``{"ed25519": [...], "mldsa87":
[...]}``, public keys, raw, base64).  It ADDS keys; it cannot remove the
production anchors or switch any check off.  Because an extra trusted key is
an extra way to run native code in the server, the file is refused (and
nothing extra is trusted) unless it is owned by root and writable by nobody
else: the account the server runs as owns the modules directory, so a file it
could rewrite would vouch only for whoever already controls that directory.
Every server process that uses it logs a warning.
"""

import base64
import json
import logging
import os
import stat
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

# Owner the trust file must have (POSIX).  A module attribute so tests, which
# cannot create root-owned files, can point it at their own uid.
REQUIRED_OWNER_UID = 0
# The write bits for group and others: a trust file with either is refused.
_GROUP_OR_OTHER_WRITE = 0o022

_CACHE: dict = {}
_WARNED: set = set()


def configured_path() -> Optional[str]:
    """``license.dev_module_trust_file`` from sysmanage.yaml, or None."""
    try:
        # pylint: disable-next=import-outside-toplevel
        from backend.config.config import get_config

        value = (get_config().get("license") or {}).get("dev_module_trust_file")
    except (ImportError, AttributeError, OSError) as exc:
        logger.debug("no configuration for dev module signing keys: %s", exc)
        return None
    return str(value) if value else None


def file_problem(path: str) -> Optional[str]:
    """Why ``path`` must not be trusted, or None when it may be."""
    try:
        info = os.stat(path)
    except OSError as exc:
        return f"cannot read it: {exc}"
    if not stat.S_ISREG(info.st_mode):
        return "it is not a regular file"
    if os.name == "nt":
        return None
    if info.st_uid != REQUIRED_OWNER_UID:
        return f"it is owned by uid {info.st_uid}, not root"
    if info.st_mode & _GROUP_OR_OTHER_WRITE:
        return "it is writable by group or others"
    return None


def _keys_from(path: str) -> Tuple[List[str], List[str]]:
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    ed25519 = [str(key) for key in data.get("ed25519") or []]
    mldsa = [str(key) for key in data.get("mldsa87") or []]
    for key in ed25519 + mldsa:
        base64.b64decode(key, validate=True)
    return ed25519, mldsa


def dev_keys() -> Tuple[List[str], List[str]]:
    """``(ed25519, ml-dsa-87)`` development public keys, base64; empty lists
    unless a safe trust file is configured."""
    path = configured_path()
    if not path:
        return [], []
    problem = file_problem(path)
    if problem:
        logger.error(
            "Ignoring license.dev_module_trust_file %s: %s. No development "
            "module signing key is trusted.",
            path,
            problem,
        )
        return [], []
    info = os.stat(path)
    stamp = (path, info.st_mtime_ns, info.st_size)
    if stamp not in _CACHE:
        try:
            _CACHE[stamp] = _keys_from(path)
        except (OSError, ValueError, AttributeError) as exc:
            logger.exception(
                "Ignoring license.dev_module_trust_file %s: unreadable (%s).", path, exc
            )
            return [], []
    if stamp not in _WARNED:
        _WARNED.add(stamp)
        logger.warning(
            "DEVELOPMENT module signing keys are trusted (%s, %d Ed25519, %d "
            "ML-DSA-87): Pro+ engines signed on a developer's machine will load. "
            "Never configure this on a production server.",
            path,
            len(_CACHE[stamp][0]),
            len(_CACHE[stamp][1]),
        )
    return _CACHE[stamp]
