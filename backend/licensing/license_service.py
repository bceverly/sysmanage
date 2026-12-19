# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
License service for Pro+ license management.

Handles:
- Loading license from configuration
- Phone-home to license server for validation
- Caching validated license in database
- Background task for periodic re-validation
- Offline operation (no time limit; the license's own expiry bounds it)
- Module update checking
"""

import asyncio
import random
from datetime import datetime, timezone
from typing import Optional

import aiohttp
from sqlalchemy.orm import sessionmaker

from backend.config.config import get_config
from backend.licensing.features import (
    TIER_FEATURES,
    TIER_MODULES,
    FeatureCode,
    LicenseTier,
    ModuleCode,
)
from backend.licensing.module_loader import module_loader
from backend.licensing.public_key import fetch_public_key, get_public_key_pem
from backend.licensing.validator import (
    LicensePayload,
    ValidationResult,
    check_expiration,
    hash_license_key,
    validate_license,
)
from backend.persistence import db as db_module
from backend.persistence.models import ProPlusLicense, ProPlusLicenseValidationLog
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.license_service")

# Default phone-home interval in hours
DEFAULT_PHONE_HOME_INTERVAL = 24

# Default module update check interval in hours
DEFAULT_MODULE_UPDATE_INTERVAL = 6

# _last_phone_home_at(): the database could not say.
_UNKNOWN = object()

# Default modules path
DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"


class LicenseService:
    """
    Service for managing Pro+ license validation and caching.
    """

    def __init__(self):
        self._cached_license: Optional[LicensePayload] = None
        self._license_key: Optional[str] = None
        self._license_key_hash: Optional[str] = None
        self._phone_home_task: Optional[asyncio.Task] = None
        self._module_update_task: Optional[asyncio.Task] = None
        # The license server's last ``next_check_after`` (22.4), if any.
        self._next_check_after: Optional[float] = None
        self._initialized = False

    @property
    def cached_license(self) -> Optional[LicensePayload]:
        """Get the currently cached license payload."""
        return self._cached_license

    @property
    def is_pro_plus_active(self) -> bool:
        """Check if Pro+ is currently active."""
        return self._cached_license is not None

    @property
    def license_tier(self) -> Optional[str]:
        """Get the current license tier."""
        if self._cached_license:
            return self._cached_license.tier.value
        return None

    def _get_license_config(self) -> dict:
        """Get license configuration from config file."""
        config = get_config()
        return config.get("license", {})

    def _get_phone_home_url(self) -> Optional[str]:
        """Get the phone-home URL from config."""
        license_config = self._get_license_config()
        return license_config.get("phone_home_url")

    def _get_phone_home_interval(self) -> int:
        """Get the phone-home interval in hours."""
        license_config = self._get_license_config()
        return license_config.get(
            "phone_home_interval_hours", DEFAULT_PHONE_HOME_INTERVAL
        )

    def _get_modules_path(self) -> str:
        """Get the path for storing downloaded modules."""
        license_config = self._get_license_config()
        return license_config.get("modules_path", DEFAULT_MODULES_PATH)

    def _get_module_update_interval(self) -> int:
        """Get the module update check interval in hours."""
        license_config = self._get_license_config()
        return license_config.get(
            "module_update_interval_hours", DEFAULT_MODULE_UPDATE_INTERVAL
        )

    @staticmethod
    async def _validate_with_key(license_key: str):
        """Validate against the cached public key; if that fails, fetch a
        fresh key (it may have been rotated) and try once more.  None when no
        key is available at all."""
        public_key_pem = await get_public_key_pem()
        if not public_key_pem:
            return None
        result = validate_license(license_key, public_key_pem)
        if result.valid:
            return result
        fresh = await fetch_public_key()
        if fresh and fresh != public_key_pem:
            logger.info(
                "License did not verify with the cached key; retrying with a fresh one"
            )
            return validate_license(license_key, fresh)
        return result

    async def initialize(self, update_now: bool = True) -> None:
        """
        Initialize the license service.

        This loads the license from config, validates it locally,
        and starts the phone-home background task.
        """
        if self._initialized:
            logger.debug("License service already initialized")
            return

        logger.info("Initializing license service")

        # Get license key from config
        license_config = self._get_license_config()
        license_key = license_config.get("key")

        if not license_key:
            logger.info("No license key configured - running as Community Edition")
            self._initialized = True
            return

        # Validate the license locally (cached key first, Phase 22.4)
        result = await self._validate_with_key(license_key)
        if result is None:
            logger.warning("Failed to fetch public key - cannot validate license")
            self._log_validation("local", "failure", "No public key available")
            self._initialized = True
            return
        if not result.valid:
            logger.warning("License validation failed: %s", result.error)
            self._log_validation("local", "failure", result.error)
            self._initialized = True
            return

        # Store the validated license
        self._cached_license = result.payload
        self._license_key = license_key
        self._license_key_hash = hash_license_key(license_key)

        # Log any warnings
        if result.warning:
            logger.warning("License warning: %s", result.warning)

        # Save to database
        self._save_license_to_db()

        # Log successful validation
        self._log_validation("local", "success")

        logger.info(
            "Pro+ license activated: tier=%s, license_id=%s, expires=%s",
            result.payload.tier.value,
            result.payload.license_id,
            result.payload.expires_at.isoformat(),
        )

        # Module updates.  Operator tooling (``sysmanage_migrate``) checks now
        # and reads the failures; the server does it in the background
        # (Phase 22.4): a fleet of customer servers restarted together each
        # blocked its startup on the license server, all at the same moment.
        if update_now:
            await module_loader.check_and_update_on_startup()

        # Start the license-check background task -- with or without a
        # phone-home URL: an offline (air-gapped) server still has its
        # license's expiry checked while it runs, not only at startup.
        self._phone_home_task = asyncio.create_task(self._phone_home_loop())

        # Start module update check background task -- on the leader worker
        # only (22.2): the download is one fetch per server, not one per
        # worker.  Every worker swaps the downloaded build in by itself
        # (engine_swap compares what it runs with what is on disk).
        if self._get_phone_home_url():
            from backend.startup.leadership import (  # noqa: PLC0415
                singleton_task,
            )

            self._module_update_task = singleton_task(
                self._module_update_loop(check_soon=not update_now)
            )

        self._initialized = True

    async def shutdown(self) -> None:
        """Shutdown the license service and cancel background tasks."""
        tasks_to_cancel = []
        if self._phone_home_task:
            self._phone_home_task.cancel()
            tasks_to_cancel.append(self._phone_home_task)
        if self._module_update_task:
            self._module_update_task.cancel()
            tasks_to_cancel.append(self._module_update_task)

        if tasks_to_cancel:
            # Use gather with return_exceptions to handle CancelledError without
            # swallowing unexpected cancellations of shutdown() itself
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
        logger.info("License service shut down")

    def _save_license_to_db(self) -> None:
        """Save validated license to database."""
        if not self._cached_license:
            return

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                # Check if license already exists
                existing = (
                    session.query(ProPlusLicense)
                    .filter(
                        ProPlusLicense.license_id == self._cached_license.license_id
                    )
                    .first()
                )

                now = datetime.now(timezone.utc).replace(tzinfo=None)

                if existing:
                    # Update existing license
                    existing.license_key_hash = self._license_key_hash
                    existing.tier = self._cached_license.tier.value
                    existing.features = self._cached_license.features
                    existing.modules = self._cached_license.modules
                    existing.expires_at = self._cached_license.expires_at.replace(
                        tzinfo=None
                    )
                    existing.offline_days = self._cached_license.offline_days
                    existing.is_active = True
                    existing.updated_at = now
                else:
                    # Create new license record
                    new_license = ProPlusLicense(
                        license_key_hash=self._license_key_hash,
                        license_id=self._cached_license.license_id,
                        tier=self._cached_license.tier.value,
                        features=self._cached_license.features,
                        modules=self._cached_license.modules,
                        expires_at=self._cached_license.expires_at.replace(tzinfo=None),
                        offline_days=self._cached_license.offline_days,
                        is_active=True,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(new_license)

                session.commit()
                logger.debug("License saved to database")
            except Exception as e:
                logger.exception("Failed to save license to database: %s", e)
                session.rollback()

    def _log_validation(
        self,
        validation_type: str,
        result: str,
        error_message: Optional[str] = None,
        details: Optional[dict] = None,
    ) -> None:
        """Log a validation attempt to the database."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                log_entry = ProPlusLicenseValidationLog(
                    license_id=(
                        self._cached_license.license_id
                        if self._cached_license
                        else None
                    ),
                    validation_type=validation_type,
                    result=result,
                    error_message=error_message,
                    details=details,
                    validated_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
                session.add(log_entry)
                session.commit()
            except Exception as e:
                logger.exception("Failed to log validation: %s", e)
                session.rollback()

    async def _phone_home_loop(self) -> None:
        """Background task for periodic phone-home validation.

        Phase 22.4: a fixed 5-minute first check then a fixed interval kept
        customers that restarted together (a release, a cloud region's
        maintenance) calling the license server in the same minute forever.
        The first check waits a random 5-30 minutes, every interval varies
        +/-25%, and a ``next_check_after`` (seconds) in the server's answer
        is honored -- the license server can spread its own load.

        Every cycle first checks the license's own term: offline operation has
        no time limit, so this is what retires an expired license on a server
        that runs for months without a restart or a reachable license server."""
        interval_seconds = self._get_phone_home_interval() * 3600
        await asyncio.sleep(_jittered_between(300, 1800))

        while self._cached_license:
            self._next_check_after = None
            try:
                if self._check_license_term():
                    await self._phone_home()
            except Exception as e:
                logger.exception("Phone-home error: %s", e)

            await asyncio.sleep(self._next_check_after or _jittered(interval_seconds))

    async def _module_update_loop(self, check_soon: bool = False) -> None:
        """Background task for periodic module update checks.

        ``check_soon``: the server skipped the startup check (it runs in the
        background, Phase 22.4); do it within the first 1-5 minutes -- after
        startup has loaded the cached engines -- instead of 30."""
        interval_seconds = self._get_module_update_interval() * 3600
        if check_soon:
            await asyncio.sleep(_jittered_between(60, 300))
        else:
            await asyncio.sleep(_jittered_between(1800, 3600))

        while True:
            try:
                logger.debug("Running periodic module update check")
                await module_loader.check_and_update_on_startup()
            except Exception as e:
                logger.exception("Module update check error: %s", e)

            await asyncio.sleep(_jittered(interval_seconds))

    async def _phone_home(self) -> bool:
        """
        Phone home to license server for validation.

        Returns:
            True if validation succeeded, False otherwise
        """
        if not self._cached_license or not self._license_key:
            return False

        phone_home_url = self._get_phone_home_url()
        if not phone_home_url:
            logger.debug("No phone-home URL configured")
            return True

        try:
            check_url = f"{phone_home_url.rstrip('/')}/v1/check"
            async with (
                aiohttp.ClientSession() as session,
                session.post(
                    check_url,
                    json={
                        "license_key": self._license_key,
                    },
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response,
            ):
                if response.status == 200:
                    data = await response.json()
                    self._next_check_after = _server_hint(data.get("next_check_after"))
                    if data.get("valid"):
                        self._update_phone_home_timestamp()
                        self._log_validation("phone_home", "success")
                        logger.info("Phone-home validation successful")
                        return True
                    else:
                        # License revoked
                        revocation_reason = data.get("reason", "Unknown")
                        logger.warning("License revoked: %s", revocation_reason)
                        self._log_validation(
                            "phone_home",
                            "failure",
                            f"License revoked: {revocation_reason}",
                        )
                        self._deactivate_license()
                        return False
                else:
                    logger.warning("Phone-home returned status %d", response.status)
                    self._log_validation(
                        "phone_home",
                        "error",
                        f"HTTP status {response.status}",
                    )
                    return self._check_offline_grace()

        except aiohttp.ClientError as e:
            logger.warning("Phone-home network error: %s", e)
            self._log_validation("phone_home", "error", str(e))
            return self._check_offline_grace()
        except Exception as e:
            logger.exception("Phone-home unexpected error: %s", e)
            self._log_validation("phone_home", "error", str(e))
            return self._check_offline_grace()

    def _check_license_term(self) -> bool:
        """Retire the license once it is past its expiry and grace period
        (the same rule ``validate_license`` applies at load).  True while it
        is still in force."""
        if not self._cached_license:
            return False
        valid, warning = check_expiration(self._cached_license.expires_at)
        if valid:
            if warning:
                logger.warning("License warning: %s", warning)
            return True
        logger.warning(
            "License %s expired (%s) and is past its grace period",
            self._cached_license.license_id,
            self._cached_license.expires_at,
        )
        self._log_validation("local", "failure", "License has expired")
        self._deactivate_license()
        return False

    def _update_phone_home_timestamp(self) -> None:
        """Update the last phone-home timestamp in database."""
        if not self._cached_license:
            return

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                license_record = (
                    session.query(ProPlusLicense)
                    .filter(
                        ProPlusLicense.license_id == self._cached_license.license_id
                    )
                    .first()
                )
                if license_record:
                    license_record.last_phone_home_at = datetime.now(
                        timezone.utc
                    ).replace(tzinfo=None)
                    session.commit()
            except Exception as e:
                logger.exception("Failed to update phone-home timestamp: %s", e)
                session.rollback()

    def _check_offline_grace(self) -> bool:
        """The license server could not be reached: keep the license.

        Offline operation is supported by design, without a time limit, so an
        air-gapped server (or one whose network to the license server is down
        for good) keeps its license.  What bounds a license is its signed
        expiry, which ``validate_license`` enforces at every load whether or
        not the license server answers; revocation needs a successful
        phone-home, so a server that never reaches it never learns of one.

        The license's ``offline_days`` is when this starts to WARN, not a
        cutoff: past it the log says how long the server has been out of
        contact.  Reading the last contact is only for that message -- if the
        database cannot answer, the license is kept all the same (by this
        policy, not because of the error).

        Returns:
            True when a license is loaded (it stays active), False without one.
        """
        if not self._cached_license:
            return False

        expires = self._cached_license.expires_at
        last_contact = self._last_phone_home_at()
        if last_contact is _UNKNOWN:
            logger.warning(
                "License server unreachable; time since the last contact unknown. "
                "The license stays active until it expires (%s).",
                expires,
            )
            return True
        if last_contact is None:
            logger.info(
                "License server not reached yet; operating offline. The license "
                "stays active until it expires (%s).",
                expires,
            )
            return True

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        offline_days = (now - last_contact).days
        if offline_days > self._cached_license.offline_days:
            logger.warning(
                "License server not reached for %d days (expected at least every "
                "%d). The license stays active until it expires (%s); "
                "revocations and engine updates cannot reach this server until "
                "it reconnects.",
                offline_days,
                self._cached_license.offline_days,
                expires,
            )
        else:
            logger.info(
                "License server unreachable; operating offline (last contact %d "
                "days ago).",
                offline_days,
            )
        return True

    def _last_phone_home_at(self):
        """The last successful phone-home: a datetime, None if there never was
        one, or ``_UNKNOWN`` if the database could not say."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )
        try:
            with session_local() as session:
                license_record = (
                    session.query(ProPlusLicense)
                    .filter(
                        ProPlusLicense.license_id == self._cached_license.license_id
                    )
                    .first()
                )
                return license_record.last_phone_home_at if license_record else None
        except Exception as e:  # pylint: disable=broad-exception-caught
            logger.warning("Could not read the last license-server contact: %s", e)
            return _UNKNOWN

    def _deactivate_license(self) -> None:
        """Deactivate the current license."""
        if not self._cached_license:
            return

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                license_record = (
                    session.query(ProPlusLicense)
                    .filter(
                        ProPlusLicense.license_id == self._cached_license.license_id
                    )
                    .first()
                )
                if license_record:
                    license_record.is_active = False
                    license_record.updated_at = datetime.now(timezone.utc).replace(
                        tzinfo=None
                    )
                    session.commit()
            except Exception as e:
                logger.exception("Failed to deactivate license: %s", e)
                session.rollback()

        self._cached_license = None
        self._license_key = None
        logger.warning("License deactivated")

    @staticmethod
    def _allowed_for_active_tenant_edition(item, tier_map: dict) -> bool:
        """Phase 13.1.J -- gate ``item`` (a FeatureCode/ModuleCode) down to the
        ACTIVE tenant's edition when one is in scope.

        With multi-tenancy the server may be licensed at the top SaaS tier (so it
        physically hosts every engine), but each tenant is independently assigned
        a Community / Professional / Enterprise edition.  When a tenant is in
        scope, an item is only available if it also belongs to that edition's
        tier -- so a Community tenant on an Enterprise-licensed server 402s on
        Pro+ surfaces, and an edition up/down-grade takes effect without a
        redeploy.  Resolution of *which* tenant is active (and its edition) lives
        in the licensed multitenancy_engine; this consults the OSS seam, which
        returns ``None`` (→ the global license governs, unchanged) for server
        scope / single-tenant / unlicensed.
        """
        # Local import keeps the licensing layer free of a hard dependency on the
        # tenant-edition seam (and any import cycle through the engine seam).
        from backend.services.tenant_edition import (
            edition_for_active_tenant,
        )  # noqa: PLC0415

        edition = edition_for_active_tenant()
        if edition is None:
            return True
        try:
            tier = LicenseTier(edition)
        except ValueError:
            logger.warning(
                "Unknown active-tenant edition %r; not restricting gating", edition
            )
            return True
        return item in tier_map.get(tier, set())

    def has_feature(self, feature: FeatureCode) -> bool:
        """
        Check if the current license includes a feature.

        Args:
            feature: The feature to check for

        Returns:
            True if the feature is enabled
        """
        if not self._cached_license:
            return False
        if feature.value not in self._cached_license.features:
            return False
        return self._allowed_for_active_tenant_edition(feature, TIER_FEATURES)

    def has_module(self, module: ModuleCode) -> bool:
        """
        Check if the current license includes a module.

        Args:
            module: The module to check for

        Returns:
            True if the module is available
        """
        if not self._cached_license:
            return False
        if module.value not in self._cached_license.modules:
            return False
        return self._allowed_for_active_tenant_edition(module, TIER_MODULES)

    def get_license_info(self) -> Optional[dict]:
        """
        Get information about the current license.

        Returns:
            Dictionary with license info, or None if no license
        """
        if not self._cached_license:
            return None

        return {
            "license_id": self._cached_license.license_id,
            "tier": self._cached_license.tier.value,
            "features": self._cached_license.features,
            "modules": self._cached_license.modules,
            "expires_at": self._cached_license.expires_at.isoformat(),
            "customer_name": self._cached_license.customer_name,
            "parent_hosts": self._cached_license.parent_hosts,
            "child_hosts": self._cached_license.child_hosts,
        }

    async def install_license(self, license_key: str) -> ValidationResult:
        """
        Install a new license key.

        Args:
            license_key: The license key to install

        Returns:
            ValidationResult with success/failure details
        """
        result = await self._validate_with_key(license_key)
        if result is None:
            return ValidationResult(
                valid=False, error="Failed to fetch public key from license server"
            )
        if not result.valid:
            self._log_validation("install", "failure", result.error)
            return result

        # Store the validated license
        self._cached_license = result.payload
        self._license_key = license_key
        self._license_key_hash = hash_license_key(license_key)

        # Save to database
        self._save_license_to_db()

        # Log successful installation
        self._log_validation("install", "success")

        logger.info(
            "License installed: tier=%s, license_id=%s",
            result.payload.tier.value,
            result.payload.license_id,
        )

        # Restart phone-home task if needed
        if self._phone_home_task:
            self._phone_home_task.cancel()
        if self._get_phone_home_url():
            self._phone_home_task = asyncio.create_task(self._phone_home_loop())

        return result


# Global license service instance
license_service = LicenseService()


# Phase 22.4: license-server calls spread across customers.
_SPREAD = 0.25
_MIN_HINT_SECONDS = 300
_MAX_HINT_SECONDS = 7 * 86400


def _jittered(seconds: float) -> float:
    """``seconds`` varied by +/-25%."""
    return seconds * random.uniform(1 - _SPREAD, 1 + _SPREAD)  # nosec B311


def _jittered_between(low: float, high: float) -> float:
    return random.uniform(low, high)  # nosec B311


def _server_hint(value) -> Optional[float]:
    """The license server's ``next_check_after`` (seconds), bounded, or None."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return min(max(seconds, _MIN_HINT_SECONDS), _MAX_HINT_SECONDS)
