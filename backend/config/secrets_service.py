# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Config secrets accessor -- Phase 13.1.H (config classification).

Implements the "**secrets go to OpenBAO by default**" rule from
``docs/planning/config-classification.md`` §1/§3.  B-bucket secrets
(``jwt_secret``, ``password_salt``, ``admin_password``, the DB password,
per-tenant SMTP password, license key, MaxMind key, …) are read from
OpenBAO; during the migration window the legacy ``sysmanage.yaml`` value is
honored as a fallback with a one-time deprecation warning.

This is the additive backbone: it changes no call sites on its own.  Each
option is migrated by switching its accessor to call :func:`get_secret`
with a ``yaml_getter`` that returns the legacy value -- a one-line change
per secret -- and then dropping the YAML key in a later major.

The OpenBAO read is best-effort and never raises: if vault is disabled or
unreachable, it returns ``None`` and the YAML fallback (or ``default``)
applies, so a deployment that hasn't migrated its secrets keeps working.
"""

import logging
import random
import threading
import time
from typing import Any, Callable, Optional

from backend.config import config

logger = logging.getLogger(__name__)

# All SysManage config secrets live in one KV-v2 secret under the vault's
# configured mount, keyed by name (jwt_secret, password_salt, ...).  The
# secure-installation script primes this on a fresh install.
_CONFIG_SECRET_SUBPATH = "sysmanage/config"  # nosec B105

# Track which secrets we've already warned about so the deprecation notice
# is logged once per process, not on every read.
_warned: set = set()

# In-process cache of the consolidated config secret bag.  OpenBAO is the
# source of truth but reading it per secret lookup is too costly, so we cache
# the whole bag for a short TTL.  Guarded by a lock for thread safety.
_CACHE_TTL_SECONDS = 30
_cache_lock = threading.Lock()
_cache_bag: Optional[dict] = None
_cache_expiry: float = 0.0
# Negative caching: distinguishes "fetched, got nothing" from "not fetched
# yet" so a missing/unreachable OpenBAO isn't hit on every secret lookup
# (each miss costs a connection-retry timeout).
_cache_fetched: bool = False
# Phase 22.2: single flight.  When the cache expired, every thread that asked
# in that moment read OpenBAO itself -- a burst of identical reads (and, with
# OpenBAO down, a burst of connection timeouts).  One thread refreshes; the
# others wait for it and use its result.  The TTL varies +/-_CACHE_TTL_SPREAD
# so the server's worker processes do not refresh in step either.
_refresh_lock = threading.Lock()
_CACHE_TTL_SPREAD = 0.2


def _config_secret_path() -> str:
    """KV-v2 read path for the consolidated config secret."""
    mount = config.get_vault_mount_path()
    return f"{mount}/data/{_CONFIG_SECRET_SUBPATH}"


def invalidate_cache() -> None:
    """Drop the cached secret bag (call after writing secrets)."""
    global _cache_bag, _cache_expiry, _cache_fetched  # pylint: disable=global-statement
    with _cache_lock:
        _cache_bag = None
        _cache_expiry = 0.0
        _cache_fetched = False


def get_config_secret_bag() -> Optional[dict]:
    """Return the full config-secret dict from OpenBAO (cached); None on miss.

    Best-effort and never raises: if vault is disabled or unreachable, returns
    ``None`` so callers fall back to YAML.
    """
    global _cache_bag, _cache_expiry, _cache_fetched  # pylint: disable=global-statement
    if not config.is_vault_enabled():
        return None
    hit, bag = _cached()
    if hit:
        return bag
    with _refresh_lock:
        # Another thread may have refreshed while this one waited.
        hit, bag = _cached()
        if hit:
            return bag
        bag = _read_bag_from_openbao()
        ttl = _CACHE_TTL_SECONDS * random.uniform(  # nosec B311  # spreading load
            1 - _CACHE_TTL_SPREAD, 1 + _CACHE_TTL_SPREAD
        )
        with _cache_lock:
            _cache_bag = bag
            _cache_expiry = time.time() + ttl
            _cache_fetched = True
    return bag


def _cached():
    """``(True, bag)`` while the cache is fresh -- a cached miss (None)
    included, so an absent/down OpenBAO isn't re-probed on every lookup --
    else ``(False, None)``."""
    with _cache_lock:
        if _cache_fetched and time.time() < _cache_expiry:
            return True, _cache_bag
    return False, None


def _read_bag_from_openbao() -> Optional[dict]:
    """Uncached read of the config-secret bag; never raises."""
    try:
        # Late import: avoids an import cycle and keeps this module importable
        # where the vault service (and its deps) aren't needed.
        from backend.services.vault_service import VaultService  # noqa: PLC0415

        data = VaultService().retrieve_secret(_config_secret_path())
        return data if isinstance(data, dict) else None
    except Exception as exc:  # noqa: BLE001 - vault optional + best-effort
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.debug("OpenBAO config secret bag unavailable: %s", exc)
        return None


def _from_openbao(name: str) -> Optional[Any]:
    """Best-effort read of one secret from the cached bag; never raises."""
    bag = get_config_secret_bag()
    if not isinstance(bag, dict):
        return None
    value = bag.get(name)
    return value if value not in (None, "") else None


def store_config_secrets(secrets: dict) -> bool:
    """Write/merge ``secrets`` into the consolidated OpenBAO config secret.

    Used by the secure-installation flow to prime OpenBAO on a fresh install.
    Merges with any existing bag so individual secrets can be set without
    clobbering the rest.  Returns True on success.
    """
    if not config.is_vault_enabled():
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning("Cannot store config secrets: vault is disabled.")
        return False
    try:
        from backend.services.vault_service import VaultService  # noqa: PLC0415

        svc = VaultService()
        existing = _read_bag_from_openbao() or {}
        merged = {**existing, **{k: v for k, v in secrets.items() if v is not None}}
        # KV v2 write: POST {mount}/data/<subpath> with {"data": {...}}.
        svc._make_request(  # pylint: disable=protected-access
            "POST", _config_secret_path(), {"data": merged}
        )
        invalidate_cache()
        return True
    except Exception as exc:  # noqa: BLE001
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.exception("Failed to store config secrets in OpenBAO: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Tenant-scoped secrets (Phase 13.1) -- per-tenant config secrets (e.g. each
# tenant's SMTP password) under a per-tenant OpenBAO path.  Only meaningful
# when multi-tenancy is enabled; single-tenant deployments use the server
# accessors above.  Not cached: tenant secret reads are far less hot than the
# config bag, and a cache would have to be keyed per tenant.
# ---------------------------------------------------------------------------

_TENANT_SECRET_SUBPATH = "sysmanage/tenant"  # nosec B105


def _tenant_secret_path(tenant_id: str) -> str:
    """KV-v2 read/write path for a tenant's consolidated config secret."""
    mount = config.get_vault_mount_path()
    return f"{mount}/data/{_TENANT_SECRET_SUBPATH}/{tenant_id}/config"


def get_tenant_secret(
    tenant_id: str,
    name: str,
    *,
    default: Any = None,
) -> Any:
    """Return tenant-scoped secret ``name`` for ``tenant_id``; ``default`` on miss.

    Best-effort and never raises: returns ``default`` if vault is disabled,
    unreachable, or the secret is absent.
    """
    if not config.is_vault_enabled():
        return default
    try:
        from backend.services.vault_service import VaultService  # noqa: PLC0415

        data = VaultService().retrieve_secret(_tenant_secret_path(tenant_id))
        if not isinstance(data, dict):
            return default
        value = data.get(name)
        return value if value not in (None, "") else default
    except Exception as exc:  # noqa: BLE001 - vault optional + best-effort
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.debug("OpenBAO tenant secret unavailable for %s: %s", tenant_id, exc)
        return default


def store_tenant_secrets(tenant_id: str, secrets: dict) -> bool:
    """Write/merge ``secrets`` into ``tenant_id``'s OpenBAO config secret.

    Merges with any existing bag so individual secrets can be set without
    clobbering the rest.  Returns True on success.
    """
    if not config.is_vault_enabled():
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning("Cannot store tenant secrets: vault is disabled.")
        return False
    try:
        from backend.services.vault_service import VaultService  # noqa: PLC0415

        svc = VaultService()
        try:
            existing = svc.retrieve_secret(_tenant_secret_path(tenant_id))
            if not isinstance(existing, dict):
                existing = {}
        except Exception:  # noqa: BLE001 - absent secret is fine
            existing = {}
        merged = {**existing, **{k: v for k, v in secrets.items() if v is not None}}
        svc._make_request(  # pylint: disable=protected-access
            "POST", _tenant_secret_path(tenant_id), {"data": merged}
        )
        return True
    except Exception as exc:  # noqa: BLE001
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.exception("Failed to store tenant secrets in OpenBAO: %s", exc)
        return False


def get_secret(
    name: str,
    yaml_getter: Optional[Callable[[], Any]] = None,
    *,
    default: Any = None,
) -> Any:
    """Return secret ``name``, preferring OpenBAO over the YAML fallback.

    Args:
        name: the secret's key within the consolidated config secret.
        yaml_getter: zero-arg callable returning the legacy ``sysmanage.yaml``
            value (or a falsy value if absent).  When this supplies the
            value, a one-time deprecation warning is logged.
        default: returned when neither OpenBAO nor YAML has the secret.
    """
    value = _from_openbao(name)
    if value is not None:
        return value

    if yaml_getter is not None:
        try:
            legacy = yaml_getter()
        except Exception as exc:  # noqa: BLE001
            # Log only the exception *type*, never the message: a secret resolver
            # that raises could embed the secret value in str(exc), and the key
            # name is itself treated as sensitive.  (Clears CodeQL
            # py/clear-text-logging-sensitive-data.)  Bare ``nosemgrep`` (the
            # specific rule id would exceed the 100-char line cap) -- this line
            # logs only ``type(exc).__name__``, never a secret value.
            logger.debug(  # nosemgrep
                "YAML fallback lookup for a secret raised %s", type(exc).__name__
            )
            legacy = None
        if legacy:
            if name not in _warned:
                # Deliberately key-agnostic: the secret's *name* is treated as
                # sensitive by CodeQL's clear-text-logging query, so we don't
                # interpolate it.  The dedup set still emits one warning per
                # distinct secret; operators identify it from the surrounding
                # request context.
                logger.warning(
                    "A secret is being read from sysmanage.yaml. Secrets should "
                    "live in OpenBAO -- see docs/planning/config-classification.md "
                    "(Phase 13.1.H). The YAML fallback will be removed in a future "
                    "major."
                )
                _warned.add(name)
            return legacy

    return default
