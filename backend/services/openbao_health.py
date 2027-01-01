# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Is OpenBAO, the secret store, usable right now?  (ROADMAP 28.5, Bryan's
decision 2026-12-21.)

More and more depends on OpenBAO: stored secrets, automation script
secrets, a Mac's volume owner password, Ubuntu Pro keys waiting for a
second approver, backup keys, iCloud passwords, dynamic secret leases and
integration credentials.  An outage used to show only on the OpenBAO card
in Settings > Integrations.  This module answers, cheaply enough to ask
once a minute from every open browser:

* ``status()`` -- configured, reachable, sealed: one unauthenticated
  ``GET /v1/sys/health`` against the configured address (short timeout, no
  retries), cached for ``CACHE_SECONDS`` for the whole server.  There is ONE
  OpenBAO per server; tenants have their own mounts and tokens inside it,
  so whether it answers is the same fact for every tenant and says nothing
  about any tenant's secrets.
* ``summary()`` -- the above plus the ACTIVE tenant's count of secret
  deletes waiting for OpenBAO (``automation_secret_deletes``), cached per
  tenant, so one tenant never sees another's count; which problem to show
  (``unreachable``, ``sealed`` or ``pending_deletes``); and which features
  need OpenBAO on this server (``affected``).

Not configured (``vault.enabled`` false): nothing is probed and the answer
is ``{"configured": False, "problem": None}``.

The Pro+ alerting engine reads ``status()`` through the services bundle
(``backend/api/proplus_services.py``, member ``secret_store``) for the
"secret store unavailable" alert condition.
"""

import logging
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from backend.config import config
from backend.i18n import _

logger = logging.getLogger(__name__)

CACHE_SECONDS = 30
# A feature that just failed asks again (``fresh``) when the cached answer is
# older than this, so its error names the outage it just ran into; a burst of
# failing requests still probes at most once per FRESH_SECONDS.
FRESH_SECONDS = 5
PROBE_TIMEOUT_SECONDS = 3.0
_PENDING_CACHE_LIMIT = 1024

# sys/health answers 200 (active), 429 (standby), 472/473 (DR or
# performance standby), 501 (not initialized), 503 (sealed).  Anything else
# in the 5xx range is an OpenBAO that cannot serve secrets.
_NOT_INITIALIZED = 501
_SEALED = 503

# What needs OpenBAO, in the order the banner names them.  A feature whose
# routes live in a licensed engine names that engine's module code and is
# listed only when the engine is licensed here.
#
#   stored_secrets          api/secrets (SSH keys, certificates)
#   automation_secrets      services/automation_secrets (automation_engine)
#   volume_owner_passwords  services/volume_owner_credentials (macOS updates)
#   ubuntu_pro_keys         services/ubuntu_pro_key_hold (held enrollments)
#   backup_keys             services/backup_keys_read, backup_offsite_secrets,
#                           tenant_key_vault, backup_breakglass
#   cloud_backup_passwords  services/cloud_backup_secrets (iCloud backups)
#   dynamic_secrets         services/dynamic_secrets (secrets_engine)
#   integration_credentials config/secrets_service, api/graylog_integration,
#                           api/grafana_integration, api/external_idp
AFFECTED_FEATURES = (
    ("stored_secrets", None),
    ("automation_secrets", "automation_engine"),
    ("volume_owner_passwords", None),
    ("ubuntu_pro_keys", None),
    ("backup_keys", None),
    ("cloud_backup_passwords", None),
    ("dynamic_secrets", "secrets_engine"),
    ("integration_credentials", None),
)

_LOCK = threading.Lock()
_HEALTH: Dict[str, Any] = {"at": None, "value": None}
_PENDING: Dict[str, tuple] = {}


def _vault_config() -> Dict[str, Any]:
    try:
        return config.get_vault_config() or {}
    except (KeyError, TypeError):
        return {}


def configured() -> bool:
    """Whether this server is set up to use OpenBAO (``vault.enabled``)."""
    return bool(_vault_config().get("enabled", False))


def _sealed_from(response) -> Optional[bool]:
    """Sealed (or not initialized: it cannot serve secrets either), from the
    body when it parses, else from the status code."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        if body.get("initialized") is False:
            return True
        if isinstance(body.get("sealed"), bool):
            return body["sealed"]
    return response.status_code in (_NOT_INITIALIZED, _SEALED)


def _probe() -> Dict[str, Any]:
    """One ``sys/health`` request: {"reachable", "sealed"}."""
    cfg = _vault_config()
    base = str(cfg.get("url") or "http://localhost:8200").rstrip("/")
    try:
        timeout = min(
            float(cfg.get("timeout") or PROBE_TIMEOUT_SECONDS), PROBE_TIMEOUT_SECONDS
        )
    except (TypeError, ValueError):
        timeout = PROBE_TIMEOUT_SECONDS
    try:
        # The address is the operator's sysmanage.yaml vault.url, never
        # request data; sys/health needs no token, so none is sent.
        response = requests.get(
            f"{base}/v1/sys/health",
            params={"standbyok": "true", "perfstandbyok": "true"},
            timeout=timeout,
            verify=cfg.get("verify_ssl", True),
        )
    except requests.RequestException as error:
        logger.debug("OpenBAO health probe failed: %s", type(error).__name__)
        return {"reachable": False, "sealed": None}
    sealed = _sealed_from(response)
    if not sealed and response.status_code >= 500:
        return {"reachable": False, "sealed": None}
    return {"reachable": True, "sealed": bool(sealed)}


def status(now: Optional[float] = None, fresh: bool = False) -> Dict[str, Any]:
    """{"configured", "reachable", "sealed"} for this server's OpenBAO,
    probed at most once per ``CACHE_SECONDS`` (``FRESH_SECONDS`` when
    ``fresh``).  Never raises."""
    if not configured():
        return {"configured": False, "reachable": None, "sealed": None}
    now = time.monotonic() if now is None else now
    max_age = FRESH_SECONDS if fresh else CACHE_SECONDS
    with _LOCK:
        at = _HEALTH["at"]
        if at is None or now - at >= max_age or _HEALTH["value"] is None:
            try:
                _HEALTH["value"] = _probe()
            except Exception as error:  # pylint: disable=broad-exception-caught
                logger.debug("OpenBAO health probe error: %s", type(error).__name__)
                _HEALTH["value"] = {"reachable": False, "sealed": None}
            _HEALTH["at"] = now
        value = dict(_HEALTH["value"])
    return {"configured": True, **value}


def _tenant_key() -> str:
    # pylint: disable=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    tenant = get_active_tenant()
    return str(tenant) if tenant else ""


def pending_deletes(now: Optional[float] = None) -> Optional[int]:
    """The active tenant's secret deletes waiting for OpenBAO, cached per
    tenant for ``CACHE_SECONDS``; None when unknown."""
    # pylint: disable=import-outside-toplevel
    from backend.services import automation_secret_deletes  # noqa: PLC0415

    now = time.monotonic() if now is None else now
    key = _tenant_key()
    with _LOCK:
        cached = _PENDING.get(key)
    if cached is not None and now - cached[0] < CACHE_SECONDS:
        return cached[1]
    count = automation_secret_deletes.pending_count()
    with _LOCK:
        if len(_PENDING) >= _PENDING_CACHE_LIMIT:
            _PENDING.clear()
        _PENDING[key] = (now, count)
    return count


def affected_features() -> List[str]:
    """The features that need OpenBAO on this server, as codes the
    frontend names (``openbaoBanner.feature.*``)."""
    # pylint: disable=import-outside-toplevel
    from backend.licensing.features import ModuleCode  # noqa: PLC0415
    from backend.licensing.license_service import license_service  # noqa: PLC0415

    found = []
    for code, module in AFFECTED_FEATURES:
        if module is not None:
            try:
                if not license_service.has_module(ModuleCode(module)):
                    continue
            except Exception:  # pylint: disable=broad-exception-caught
                continue
        found.append(code)
    return found


def _problem(health: Dict[str, Any], pending: Optional[int]) -> Optional[str]:
    if not health.get("reachable"):
        return "unreachable"
    if health.get("sealed"):
        return "sealed"
    if pending:
        return "pending_deletes"
    return None


def summary(now: Optional[float] = None) -> Dict[str, Any]:
    """What the app-wide banner shows, for the active tenant."""
    health = status(now)
    if not health["configured"]:
        return {"configured": False, "problem": None}
    pending = pending_deletes(now)
    return {
        "configured": True,
        "reachable": bool(health.get("reachable")),
        "sealed": health.get("sealed"),
        "pending_secret_deletes": pending,
        "problem": _problem(health, pending),
        "affected": affected_features(),
    }


# What a feature says when it cannot act because OpenBAO is down: the cause
# and who can fix it, instead of "failed" or "OpenBAO no longer holds it".
def _outage_sentence(problem: str) -> str:
    if problem == "sealed":
        return _(
            "The secret store (OpenBAO) is sealed, so this cannot be done now. "
            "Ask an administrator to unseal OpenBAO, then try again."
        )
    return _(
        "The secret store (OpenBAO) cannot be reached, so this cannot be done "
        "now. Ask an administrator to start OpenBAO, then try again."
    )


def outage(fresh: bool = True) -> Optional[str]:
    """``unreachable`` or ``sealed`` when OpenBAO is configured and cannot
    serve secrets right now, else None (healthy or not configured).  Asked
    after something failed, so the answer is at most ``FRESH_SECONDS`` old
    by default.  Never raises."""
    try:
        health = status(fresh=fresh)
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    if not health.get("configured"):
        return None
    if not health.get("reachable"):
        return "unreachable"
    if health.get("sealed"):
        return "sealed"
    return None


def outage_detail(fresh: bool = True) -> Optional[str]:
    """The translated sentence naming the outage, or None when OpenBAO is
    not down (the failure had another cause)."""
    problem = outage(fresh)
    return _outage_sentence(problem) if problem else None


def explain(default: str) -> str:
    """``default`` (already translated), or the outage sentence when the
    failure happened because OpenBAO is down."""
    return outage_detail() or default


def reset_cache() -> None:
    """Tests: forget what was probed and counted."""
    with _LOCK:
        _HEALTH["at"] = None
        _HEALTH["value"] = None
        _PENDING.clear()
