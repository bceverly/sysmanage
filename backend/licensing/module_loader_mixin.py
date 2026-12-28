# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Update / version-query mixin for :class:`ModuleLoader`.

Extracted from ``backend.licensing.module_loader`` to keep that module under the
line-count cap.  ``ModuleLoaderUpdatesMixin`` groups the license-server version
query and the module/plugin update-and-download flow; ``ModuleLoader`` mixes it
in, so every method here remains a ``ModuleLoader`` method with identical
behavior.  The methods depend on attributes/methods defined on ``ModuleLoader``
(e.g. ``self._plugin_loader``, ``self._get_versions_url``); those resolve at
runtime via ``self`` exactly as before.
"""

import asyncio
import os
from typing import Any, Dict, List

import aiohttp

from backend.config.config import get_config
from backend.licensing import (
    engine_compat,
    engine_restart,
    engine_unavailable,
    load_report,
)
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.module_loader")

# At most this many engine downloads at once (Phase 22.4).
MAX_PARALLEL_DOWNLOADS = 3

# Version check timeout in seconds
VERSION_CHECK_TIMEOUT = 30


def _version_tuple(version: str):
    """``"1.0.19"`` -> ``(1, 0, 19)``; non-numeric parts sort as -1.

    Purely numeric comparison on purpose: a string compare puts "1.0.8" AFTER
    "1.0.19", which is precisely the mistake that let a downgrade look like an
    upgrade.
    """
    parts = []
    for part in str(version or "").split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(-1)
    return tuple(parts)


def _is_newer(candidate: str, current: str) -> bool:
    """Whether ``candidate`` is a strictly later version than ``current``."""
    return _version_tuple(candidate) > _version_tuple(current)


class ModuleLoaderUpdatesMixin:
    """License-server version query + module/plugin update flow for ModuleLoader."""

    def _load_report_headers(self) -> Dict[str, str]:
        """What runs here, for the license server (load_report; never fails)."""
        try:
            return load_report.headers(
                getattr(self, "loaded_versions", {}),
                getattr(self._plugin_loader, "noted_versions", {}),  # type: ignore[attr-defined]
                self._get_modules_path(),  # type: ignore[attr-defined]  # ModuleLoader's
            )
        except Exception:  # pylint: disable=broad-exception-caught
            logger.debug("no load report this time", exc_info=True)
            return {}

    async def query_server_versions(self) -> Dict[str, Any]:
        """
        Query the license server for latest module and plugin versions.

        Returns:
            Dictionary with "modules" and "plugins" keys, each mapping
            module_code to {"version": str, "file_hash": str}
        """
        versions_url = self._get_versions_url()
        if not versions_url:
            logger.debug("No versions URL configured")
            return {}

        # Get license key for authentication
        config = get_config()
        license_config = config.get("license", {})
        license_key = license_config.get("key")
        if not license_key:
            logger.debug("No license key configured")
            return {}

        platform_info = self._get_platform_info()

        url = (
            f"{versions_url}/"
            f"{platform_info['platform']}/{platform_info['architecture']}/"
            f"{platform_info['python_version']}"
        )

        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get(
                    url,
                    headers={
                        "X-License-Key": license_key,
                        **self._load_report_headers(),
                    },
                    timeout=aiohttp.ClientTimeout(total=VERSION_CHECK_TIMEOUT),
                ) as response,
            ):
                if response.status != 200:
                    logger.warning(
                        "Version check failed: %s returned %d",
                        url,
                        response.status,
                    )
                    return {}

                data = await response.json()

                # Parse modules
                modules_result: Dict[str, Dict[str, str]] = {}
                for mod in data.get("modules", []):
                    modules_result[mod["code"]] = {
                        "version": mod["latest_version"],
                        "file_hash": mod["file_hash"],
                    }

                # Parse plugins
                plugins_result: Dict[str, Dict[str, str]] = {}
                for plugin in data.get("plugins", []):
                    plugins_result[plugin["code"]] = {
                        "version": plugin["latest_version"],
                        "file_hash": plugin["file_hash"],
                    }

                result: Dict[str, Any] = {"modules": modules_result}
                if "plugins" in data:  # absent: which plugins exist is unknown
                    result["plugins"] = plugins_result
                # Entitled engines with no build for this platform/Python
                # (an older license server sends none: nothing to show).
                modules_path = (
                    self._get_modules_path()  # type: ignore[attr-defined]  # ModuleLoader's
                )
                # Always recorded (an empty answer clears the old list); the
                # key is present only when something is unavailable.
                unavailable = engine_unavailable.record(
                    modules_path, data.get("unavailable"), platform_info
                )
                if unavailable:
                    result["unavailable"] = unavailable
                return result

        except aiohttp.ClientError as e:
            logger.warning("Version check network error: %s", e)
            return {}
        except Exception as e:
            logger.exception("Version check error: %s", e)
            return {}

    async def check_for_updates(self) -> List[str]:
        """
        Check for module updates from the license server.

        Compares both version strings and file hashes so that
        rebuilt modules with the same version number are still
        detected as needing an update.

        Returns:
            List of module codes that have updates available
        """
        server_data = await self.query_server_versions()
        # Kept for update_modules' plugin pass: one versions call per cycle
        # (Phase 22.4; it was two, from every customer server).
        self._cycle_server_versions = server_data
        if not server_data:
            return []

        # Handle both old format (flat dict) and new format (nested with modules/plugins)
        server_versions = server_data.get("modules", server_data)
        if not isinstance(server_versions, dict):
            return []
        # A build already refused as too new for this server is not fetched
        # again every cycle (engine_compat).
        server_versions = engine_compat.drop_deferred(server_versions)

        updates_available = []

        for module_code, server_info in server_versions.items():
            server_version = server_info["version"]
            server_hash = server_info.get("file_hash", "")
            local_version = self._local_module_version(module_code)

            if local_version is None:
                # Module not downloaded yet
                logger.debug("Module %s not yet downloaded", module_code)
                updates_available.append(module_code)
            elif _is_newer(server_version, local_version):
                logger.info(
                    "Module %s has update: %s -> %s",
                    module_code,
                    local_version,
                    server_version,
                )
                updates_available.append(module_code)
            elif local_version != server_version:
                # The server is BEHIND this machine. That is normal after a
                # local `make build`, which installs engines here without
                # publishing them -- and the license server only re-indexes on
                # its own update. Treating "different" as "newer" made this a
                # DOWNGRADE: on 2026-08-29 five engines were rolled back to
                # pre-signing builds that then refused to load.
                logger.info(
                    "Module %s is NEWER here than on the license server "
                    "(%s > %s); not downgrading",
                    module_code,
                    local_version,
                    server_version,
                )
            elif server_hash:
                # Same version - compare file hashes to detect rebuilds
                local_hash = self._get_cached_module_hash(module_code)
                if local_hash and local_hash.lower() != server_hash.lower():
                    logger.info(
                        "Module %s v%s has been rebuilt (hash mismatch)",
                        module_code,
                        local_version,
                    )
                    updates_available.append(module_code)
                else:
                    logger.debug(
                        "Module %s is up to date (%s)",
                        module_code,
                        local_version,
                    )
            else:
                logger.debug(
                    "Module %s is up to date (%s)",
                    module_code,
                    local_version,
                )

        return updates_available

    def _local_module_version(self, module_code: str):
        """The newer of the recorded download and the build installed on disk.

        A build installed by hand (or by a newer server's tooling) is not in
        the download cache table; comparing the license server with the table
        alone replaced a newer installed engine with an older download
        (vuln_engine 2.0.64 -> 2.0.63 on the dev server, 2026-12-19)."""
        cached = self._get_cached_module_version(module_code)
        live_dir = os.path.join(
            self._get_modules_path(),
            f"{module_code}_{self._get_platform_info()['python_version']}",
        )
        on_disk = engine_compat.installed_version(live_dir)
        if on_disk and (cached is None or _is_newer(on_disk, cached)):
            return on_disk
        return cached

    async def update_modules(self) -> Dict[str, bool]:
        """
        Check for and download any module and plugin updates.

        Returns:
            Dictionary mapping module_code to success status
        """
        updates_needed = await self.check_for_updates()
        if not updates_needed:
            logger.info("All modules are up to date")

        # Stage, verify, then swap -- never delete first (Phase 22.4).  This
        # used to unload each engine and delete its cached file BEFORE the
        # download, and its "restore" then looked up the path it had just
        # deleted: an overloaded license server after a publish left
        # customers without engines until the next cycle (up to 6 h).  Now
        # the working engine stays loaded and cached throughout:
        # ``_download_and_cache_module`` extracts into a staging dir, verifies
        # the signature, swaps it in, records it, and only then replaces the
        # loaded module.  A failed download costs nothing.
        # Bounded: every customer server fetching every engine at once is the
        # license server's herd.
        gate = asyncio.Semaphore(MAX_PARALLEL_DOWNLOADS)

        async def _download_one(mc: str):
            async with gate:
                return mc, await self._download_and_cache_module(mc)

        download_results = await asyncio.gather(
            *[_download_one(mc) for mc in updates_needed],
            return_exceptions=True,
        )

        results = {}
        for item in download_results:
            if isinstance(item, Exception):
                logger.error("Module download raised exception: %s", item)
                continue
            module_code, success = item
            results[module_code] = success
            deferred = engine_compat.is_deferred_module(module_code)
            if success and deferred:
                logger.info(
                    "Module %s update deferred until a newer SysManage server; "
                    "the installed version stays in use",
                    module_code,
                )
            elif success:
                logger.info("Module %s updated successfully", module_code)
            else:
                logger.error(
                    "Failed to update module %s; the installed version stays in use",
                    module_code,
                )

        # Also update plugin bundles -- from the versions this cycle already got
        server_versions = getattr(self, "_cycle_server_versions", None)
        if server_versions is None:
            server_versions = await self.query_server_versions()
        self._cycle_server_versions = None
        plugin_results = await self._plugin_loader.update_plugins(server_versions)
        results.update({f"{k}_plugin": v for k, v in plugin_results.items()})

        return results

    # --- Plugin bundle methods (delegated to PluginBundleLoader) ---

    async def ensure_plugin_available(self, module_code: str) -> bool:
        """
        Ensure a plugin bundle is downloaded and available.

        Args:
            module_code: The module code (e.g., "health_engine")

        Returns:
            True if plugin is available, False otherwise
        """
        if not getattr(self, "_plugin_list_checked", False):
            # Once per process, before the first engine's bundle is asked
            # for: which bundles the license server publishes, so the
            # UI-less engines are not asked for at all (2026-11-17).  A
            # check that fails leaves the list unknown -- every engine is
            # then asked for, as before -- and is not repeated per engine.
            self._plugin_list_checked = True
            self._plugin_loader.note_published_plugins(
                await self.query_server_versions()
            )
        return await self._plugin_loader.ensure_plugin_available(module_code)

    async def check_for_plugin_updates(self) -> List[str]:
        """
        Check for plugin bundle updates from the license server.

        Returns:
            List of module codes that have plugin updates available
        """
        server_versions = await self.query_server_versions()
        return self._plugin_loader.check_for_plugin_updates(server_versions)

    async def update_plugins(self) -> Dict[str, bool]:
        """
        Check for and download any plugin bundle updates.

        Returns:
            Dictionary mapping module_code to success status
        """
        server_versions = await self.query_server_versions()
        return await self._plugin_loader.update_plugins(server_versions)

    async def check_and_update_on_startup(self) -> None:
        """
        Check for module updates on startup and download if available.

        This should be called during application startup after license validation.
        """
        logger.info("Checking for module updates...")
        # Recorded rather than raised. A failed update must not stop a server
        # BOOTING -- a transient network blip would take the whole product down,
        # and since verification now happens before the swap the existing
        # install is still intact and loadable. Operator TOOLING reads this and
        # exits non-zero, because there a wall of errors followed by "success"
        # is how a broken deployment gets shipped (observed 2026-08-29: `make
        # migrate` printed five REFUSING-to-load errors and exited 0).
        self.last_update_failures = []
        try:
            results = await self.update_modules()
            if results:
                updated = [k for k, v in results.items() if v]
                failed = [k for k, v in results.items() if not v]
                if updated:
                    logger.info("Updated modules: %s", ", ".join(updated))
                if failed:
                    self.last_update_failures = sorted(failed)
                    logger.error("Failed to update modules: %s", ", ".join(failed))
            else:
                logger.info("All modules are up to date")
        except Exception as e:
            self.last_update_failures = ["<update check raised>"]
            logger.exception("Module update check failed: %s", e)
        # A swapped engine is NOT running yet (same-path re-import returns the
        # code already mapped): say so once per pass, naming each version.
        engine_restart.log_pending_restart()
