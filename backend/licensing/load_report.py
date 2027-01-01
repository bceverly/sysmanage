# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Tell the license server which Pro+ engine and plugin versions run here.

Sent with the version check the server already makes
(``GET <license server>/api/v1/modules/versions/...``), as two headers:

* ``X-Loaded-Modules``: ``vuln_engine=2.0.72,plugin:vuln_engine=2.0.72,...``
  (the signed version of each engine and plugin loaded in this process);
* ``X-Server-Instance``: a random id kept in ``<modules>/.server-instance``,
  so two servers behind one address are told apart.  It says nothing about
  the host.

If an engine version is ever found to be malicious, the vendor can then tell
exactly which servers ran it (ROADMAP 28.14 incident runbook) instead of
only which licenses downloaded it.  ``license.report_loaded_modules: false``
in sysmanage.yaml turns it off.
"""

import os
import re
import uuid
from typing import Dict, Mapping, Optional

from backend.config.config import get_config
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.load_report")

INSTANCE_FILE = ".server-instance"
_CODE_RE = re.compile(r"[a-z0-9_]{1,64}")
_VERSION_RE = re.compile(r"[0-9A-Za-z.+~_-]{1,50}")
_INSTANCE_RE = re.compile(r"[A-Za-z0-9-]{8,64}")
MAX_HEADER = 4096


def enabled() -> bool:
    """False when sysmanage.yaml sets ``license.report_loaded_modules: false``."""
    license_config = get_config().get("license", {}) or {}
    return license_config.get("report_loaded_modules", True) is not False


def instance_id(modules_path: str) -> Optional[str]:
    """This install's random id, created on first use (None if it cannot be)."""
    path = os.path.join(modules_path, INSTANCE_FILE)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            value = handle.read().strip()
        if _INSTANCE_RE.fullmatch(value):
            return value
    except FileNotFoundError:
        # First use: no id yet, so one is created below.
        pass
    except OSError:
        return None
    value = str(uuid.uuid4())
    try:
        os.makedirs(modules_path, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
    except OSError as exc:
        logger.debug("could not keep a server instance id in %s: %s", path, exc)
        return None
    return value


def loaded_header(
    engines: Mapping[str, str], plugins: Mapping[str, str]
) -> Optional[str]:
    """The ``X-Loaded-Modules`` value, or None when nothing is loaded."""
    entries = []
    for prefix, versions in (("", engines), ("plugin:", plugins)):
        for code, version in versions.items():
            if _CODE_RE.fullmatch(code or "") and _VERSION_RE.fullmatch(
                str(version or "")
            ):
                entries.append(f"{prefix}{code}={version}")
    if not entries:
        return None
    value = ",".join(sorted(entries))
    return value if len(value) <= MAX_HEADER else None


def headers(
    engines: Mapping[str, str], plugins: Mapping[str, str], modules_path: str
) -> Dict[str, str]:
    """The extra headers for one version check (empty when turned off)."""
    if not enabled():
        return {}
    value = loaded_header(engines, plugins)
    if value is None:
        return {}
    out = {"X-Loaded-Modules": value}
    instance = instance_id(modules_path)
    if instance:
        out["X-Server-Instance"] = instance
    return out
