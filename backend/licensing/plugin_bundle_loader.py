# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Plugin bundle loader for Pro+ plugin JS bundles.

Handles downloading, verification, and caching of Pro+ plugin
bundles (IIFE JavaScript files served to the frontend).
"""

import asyncio
import hashlib
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Set

import aiofiles
import aiohttp
from sqlalchemy.orm import sessionmaker

from backend.config.config import get_config
from backend.licensing import engine_floor
from backend.licensing.module_signature import (
    ModuleSignatureError,
    verify_plugin_bundle,
)
from backend.persistence import db as db_module
from backend.persistence.models import ProPlusPluginCache
from backend.licensing.module_loader_mixin import _is_newer
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.plugin_bundle_loader")

# Default modules path
DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"

# Plugin download timeout in seconds
DOWNLOAD_TIMEOUT = 300


async def _html_title(response) -> str:
    """The <title> of a non-JSON error page, or "" (never raises)."""
    try:
        text = await response.text()
    except Exception:  # pylint: disable=broad-except
        return ""
    match = re.search(r"<title>\s*([^<]{1,200}?)\s*</title>", str(text), re.I)
    return match.group(1) if match else ""


class PluginBundleLoader:
    """
    Loader for Pro+ plugin JS bundles.

    Handles downloading plugin bundles from the license server,
    verifying their integrity, and caching them locally.
    """

    def __init__(self):
        self._initialized = False
        self.last_fetch_status: Optional[int] = (
            None  # the last refused fetch's HTTP status
        )
        # The plugin bundles the license server publishes, from its version
        # list; None until a version check has answered.  See
        # note_published_plugins.
        self._published: Optional[Set[str]] = None
        # The signed version of each plugin bundle noted here (load_report).
        self.noted_versions: Dict[str, str] = {}

    def note_published_plugins(self, server_versions: Optional[Dict]) -> None:
        """Remember which engines have a UI plugin bundle on the license server.

        Most engines ship no UI plugin.  Every worker used to ask the license
        server for each of their bundles at startup -- six workers times the
        UI-less engines at once -- and the server answered the later ones
        with 429 Too Many Requests, about fifty false ERRORs per start
        (2026-11-17).  The version check already lists every published
        bundle, so an engine missing from that list is not asked for at all.

        Only a version check that answered counts: an empty or failed one
        (``{}``, no "plugins" key) leaves the list unknown, and every engine
        is asked for as before.
        """
        if server_versions and "plugins" in server_versions:
            self._published = set(server_versions["plugins"])

    def publishes_plugin(self, module_code: str) -> bool:
        """False only when the license server's list is known and lacks it."""
        return self._published is None or module_code in self._published

    def _get_modules_path(self) -> str:
        """Get the path for storing downloaded modules."""
        config = get_config()
        license_config = config.get("license", {})
        return license_config.get("modules_path", DEFAULT_MODULES_PATH)

    def _get_plugin_download_url(self) -> Optional[str]:
        """Get the base URL for plugin bundle downloads."""
        config = get_config()
        license_config = config.get("license", {})
        phone_home_url = license_config.get("phone_home_url")
        if phone_home_url:
            return f"{phone_home_url.rstrip('/')}/api/v1/modules/download-plugin"
        return None

    def _compute_file_hash(self, file_path: str) -> str:
        """Compute SHA-512 hash of a file."""
        sha512 = hashlib.sha512()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha512.update(chunk)
        return sha512.hexdigest()

    def initialize(self) -> None:
        """Initialize the plugin loader and ensure modules directory exists."""
        if self._initialized:
            return

        modules_path = self._get_modules_path()
        try:
            Path(modules_path).mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.exception("Failed to create modules directory: %s", e)

        self._initialized = True

    def _get_cached_plugin_version(self, module_code: str) -> Optional[str]:
        """Get the cached version of a plugin bundle from the database."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entry = (
                    session.query(ProPlusPluginCache)
                    .filter(ProPlusPluginCache.module_code == module_code)
                    .order_by(ProPlusPluginCache.downloaded_at.desc())
                    .first()
                )
                if cache_entry:
                    return cache_entry.version
                return None
            except Exception as e:
                logger.exception("Error querying cached plugin version: %s", e)
                return None

    def _get_cached_plugin_hash(self, module_code: str) -> Optional[str]:
        """Get the cached file hash of a plugin bundle from the database."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entry = (
                    session.query(ProPlusPluginCache)
                    .filter(ProPlusPluginCache.module_code == module_code)
                    .order_by(ProPlusPluginCache.downloaded_at.desc())
                    .first()
                )
                if cache_entry:
                    return cache_entry.file_hash
                return None
            except Exception as e:
                logger.exception("Error querying cached plugin hash: %s", e)
                return None

    @staticmethod
    async def _log_failed_download(url: str, response) -> None:
        """Log a non-200 plugin download at the level it deserves.

        Most engines ship NO UI plugin (query packs, advisor, virtualization
        ... their screens live in the OSS frontend or do not exist yet), and
        the license server answers those with 404 "Plugin bundle not found
        for specified code/version" -- no bundle is registered for the code.
        That is the normal answer, not a fault, and logging it as an ERROR put
        thirteen false errors in every startup log. It is INFO.

        Everything else stays an ERROR: a registered bundle whose FILE is
        missing on the server ("Plugin bundle file not found on server"), an
        entitlement refusal, a server error.
        """
        detail = ""
        try:
            body = await response.json(content_type=None)
            detail = str((body or {}).get("detail") or "")
        except Exception:  # pylint: disable=broad-except
            # Not JSON: usually a proxy's HTML page.  Its <title> says why
            # (2026-12-29: "400 Request Header Or Cookie Too Large" from the
            # license server's nginx, logged as a bare "returned 400").
            detail = await _html_title(response)
        if response.status == 429:
            # The license server is throttling this server; nothing is wrong
            # with the bundle, and the next update check fetches it.
            logger.warning(
                "The license server is rate-limiting plugin downloads (429); "
                "%s will be fetched at the next update check",
                url.rstrip("/").rsplit("/", 2)[-2],
            )
            return
        if response.status == 404 and detail.startswith("Plugin bundle not found"):
            logger.info(
                "No UI plugin bundle published for %s (engines without a "
                "plugin UI are normal)",
                url.rstrip("/").rsplit("/", 2)[-2],
            )
            return
        logger.error(
            "Plugin download failed: %s returned %d%s",
            url,
            response.status,
            f" ({detail})" if detail else "",
        )

    async def _fetch_bundle_to_temp(
        self, url: str, license_key: str, temp_path: str
    ) -> Optional[tuple]:
        """Stream the bundle to ``temp_path``.

        Returns ``(expected_hash, version)`` from the response headers, or
        ``None`` if the server did not return the bundle.
        """
        async with (
            aiohttp.ClientSession() as session,
            session.get(
                url,
                headers={"X-License-Key": license_key},
                timeout=aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT),
            ) as response,
        ):
            if response.status != 200:
                self.last_fetch_status = response.status
                await self._log_failed_download(url, response)
                return None

            expected_hash = response.headers.get("X-Content-SHA512")
            actual_version = response.headers.get("X-Module-Version")

            async with aiofiles.open(temp_path, "wb") as f:
                async for chunk in response.content.iter_chunked(8192):
                    await f.write(chunk)

        return expected_hash, actual_version

    def _verify_downloaded_bundle(
        self, temp_path: str, module_code: str, expected_hash: Optional[str]
    ) -> Optional[str]:
        """Integrity then authenticity.  Returns the file hash, or ``None``.

        ``None`` means the bundle was rejected and the caller must discard it.
        """
        actual_hash = self._compute_file_hash(temp_path)

        if expected_hash and actual_hash.lower() != expected_hash.lower():
            logger.error(
                "Plugin hash mismatch: expected %s, got %s",
                expected_hash,
                actual_hash,
            )
            return None

        # Authenticity, before this file is ever served to a browser.
        # The hash check above is transport integrity only -- its digest
        # came from the same response as the bytes -- and it is skipped
        # entirely when the header is absent.  Verify the signature the
        # bundle carries, against a key compiled into this build.
        modules_path = self._get_modules_path()
        try:
            verify_plugin_bundle(temp_path, module_code)
            # Signed but older than the bundle this server has served: a
            # downgrade or replay (engine_floor; logged and audited there).
            engine_floor.check_plugin_file(
                modules_path,
                module_code,
                temp_path,
                os.path.join(modules_path, f"{module_code}-plugin.iife.js"),
            )
        except ModuleSignatureError as exc:
            logger.error("REFUSING plugin bundle for %s: %s", module_code, exc)
            return None

        return actual_hash

    def _note_plugin(self, module_code: str, path: str) -> Optional[str]:
        """Raise the plugin's downgrade floor to ``path``; its signed version."""
        version, minimum = engine_floor.plugin_identity(path)
        engine_floor.record(
            self._get_modules_path(), engine_floor.plugin_key(module_code),
            version, minimum,
        )  # fmt: skip
        if version:
            self.noted_versions[module_code] = version
        return version

    def _download_target(self, module_code: str, version_str: str):
        """``(url, license key)`` to fetch the bundle from, or None when it
        should not be asked for at all."""
        download_url = self._get_plugin_download_url()
        if not download_url:
            logger.warning("No plugin download URL configured")
            return None
        license_key = get_config().get("license", {}).get("key")
        if not license_key:
            logger.warning("No license key configured - cannot download plugins")
            return None
        if _no_bundle_recently(module_code):
            return None  # the server said it has none, not long ago (22.4)
        if not self.publishes_plugin(module_code):
            logger.debug("No UI plugin bundle published for %s", module_code)
            return None  # not in the license server's list: do not ask
        return f"{download_url}/{module_code}/{version_str}", license_key

    async def _download_plugin_bundle(
        self, module_code: str, version: Optional[str] = None
    ) -> bool:
        """Download a plugin JS bundle from the license server."""
        version_str = version or "latest"
        target = self._download_target(module_code, version_str)
        if target is None:
            return False
        url, license_key = target

        modules_path = self._get_modules_path()
        Path(modules_path).mkdir(parents=True, exist_ok=True)
        temp_path = os.path.join(modules_path, f"{module_code}-plugin.tmp")
        final_path = os.path.join(modules_path, f"{module_code}-plugin.iife.js")

        try:
            self.last_fetch_status = None
            fetched = await self._fetch_bundle_to_temp(url, license_key, temp_path)
            if fetched is None:
                if self.last_fetch_status == 404:
                    _note_no_bundle(module_code)
                return False
            expected_hash, actual_version = fetched
            # The helper cannot see version_str, so apply the same fallback the
            # inline version used when the server omits X-Module-Version.
            actual_version = actual_version or version_str

            actual_hash = self._verify_downloaded_bundle(
                temp_path, module_code, expected_hash
            )
            if actual_hash is None:
                os.remove(temp_path)
                return False

            # Move to final location
            os.rename(temp_path, final_path)
            actual_version = (
                self._note_plugin(module_code, final_path) or actual_version
            )

            # Save to cache database
            self._save_plugin_to_cache(
                module_code=module_code,
                version=actual_version,
                file_path=final_path,
                file_hash=actual_hash,
            )

            logger.info(
                "Plugin bundle downloaded: %s v%s",
                module_code,
                actual_version,
            )
            return True

        except aiohttp.ClientError as e:
            logger.exception("Plugin download network error: %s", e)
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return False
        except Exception as e:
            logger.exception("Plugin download error: %s", e)
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return False

    def _save_plugin_to_cache(
        self,
        module_code: str,
        version: str,
        file_path: str,
        file_hash: str,
    ) -> None:
        """Save plugin bundle information to cache database."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                existing = (
                    session.query(ProPlusPluginCache)
                    .filter(
                        ProPlusPluginCache.module_code == module_code,
                    )
                    .first()
                )

                now = datetime.now(timezone.utc).replace(tzinfo=None)

                if existing:
                    existing.version = version
                    existing.file_path = file_path
                    existing.file_hash = file_hash
                    existing.downloaded_at = now
                else:
                    cache_entry = ProPlusPluginCache(
                        module_code=module_code,
                        version=version,
                        file_path=file_path,
                        file_hash=file_hash,
                        downloaded_at=now,
                    )
                    session.add(cache_entry)

                session.commit()
            except Exception as e:
                logger.exception("Failed to save plugin to cache: %s", e)
                session.rollback()

    def _remove_cached_plugin(self, module_code: str) -> None:
        """Remove a plugin from the local cache (file and database record)."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entries = (
                    session.query(ProPlusPluginCache)
                    .filter(ProPlusPluginCache.module_code == module_code)
                    .all()
                )

                for entry in cache_entries:
                    if entry.file_path and os.path.exists(entry.file_path):
                        try:
                            os.remove(entry.file_path)
                            logger.debug("Removed cached plugin: %s", entry.file_path)
                        except OSError as e:
                            logger.warning(
                                "Failed to remove plugin %s: %s", entry.file_path, e
                            )
                    session.delete(entry)

                session.commit()
            except Exception as e:
                logger.exception(
                    "Failed to remove cached plugin %s: %s", module_code, e
                )
                session.rollback()

    async def ensure_plugin_available(self, module_code: str) -> bool:
        """
        Ensure a plugin bundle is downloaded and available.

        Args:
            module_code: The module code (e.g., "health_engine")

        Returns:
            True if plugin is available, False otherwise
        """
        if not self._initialized:
            self.initialize()

        modules_path = self._get_modules_path()
        plugin_path = os.path.join(modules_path, f"{module_code}-plugin.iife.js")

        if os.path.exists(plugin_path):
            # Existence was the entire check here: a cached bundle was served
            # forever without re-verification, so anything that could write
            # this file once owned every admin browser session thereafter.
            try:
                verify_plugin_bundle(plugin_path, module_code)
                self._note_plugin(module_code, plugin_path)
                return True
            except ModuleSignatureError as exc:
                # Every install predating plugin signing has an unsigned
                # bundle here; discarding and re-fetching is the upgrade path,
                # and the replacement passes the same gate.
                logger.warning(
                    "Cached plugin for %s failed verification (%s) - "
                    "discarding it and re-downloading",
                    module_code,
                    exc,
                )
                os.remove(plugin_path)

        return await self._download_plugin_bundle(module_code)

    def check_for_plugin_updates(self, server_versions: Dict) -> List[str]:
        """
        Check for plugin bundle updates given server version data.

        Args:
            server_versions: The result of query_server_versions(),
                             a dict with "modules" and "plugins" keys.

        Returns:
            List of module codes that have plugin updates available
        """
        if not server_versions:
            return []

        self.note_published_plugins(server_versions)
        plugin_versions = server_versions.get("plugins", {})
        updates_available = []

        for module_code, server_info in plugin_versions.items():
            server_version = server_info["version"]
            server_hash = server_info.get("file_hash", "")
            local_version = self._get_cached_plugin_version(module_code)

            if local_version is None:
                logger.debug("Plugin %s not yet downloaded", module_code)
                updates_available.append(module_code)
            elif _is_newer(server_version, local_version):
                logger.info(
                    "Plugin %s has update: %s -> %s",
                    module_code,
                    local_version,
                    server_version,
                )
                updates_available.append(module_code)
            elif local_version != server_version:
                # Same rule as the engine loader: the license server being
                # BEHIND this machine is normal after a local `make build`, and
                # rolling forward to its older bundle is a downgrade. On
                # 2026-08-29 that pulled pre-signing plugin bundles which were
                # then refused, leaving those engines with no UI.
                logger.info(
                    "Plugin %s is NEWER here than on the license server "
                    "(%s > %s); not downgrading",
                    module_code,
                    local_version,
                    server_version,
                )
            elif server_hash:
                local_hash = self._get_cached_plugin_hash(module_code)
                if local_hash and local_hash.lower() != server_hash.lower():
                    logger.info(
                        "Plugin %s v%s has been rebuilt (hash mismatch)",
                        module_code,
                        local_version,
                    )
                    updates_available.append(module_code)

        return updates_available

    async def update_plugins(self, server_versions: Dict) -> Dict[str, bool]:
        """
        Check for and download any plugin bundle updates.

        Args:
            server_versions: The result of query_server_versions(),
                             a dict with "modules" and "plugins" keys.

        Returns:
            Dictionary mapping module_code to success status
        """
        updates_needed = self.check_for_plugin_updates(server_versions)
        if not updates_needed:
            logger.info("All plugin bundles are up to date")
            return {}

        # The installed bundle stays until its replacement has downloaded and
        # verified: _download_plugin_bundle renames the new file over it and
        # updates its cache row.  Removing it first (as this did until
        # 2026-12-30) turned a failed download -- a license server restarting
        # answers 502 -- into an engine with no UI until the next cycle, and
        # left the downgrade check nothing to compare the new bundle with.
        # Download all plugin bundles in parallel
        async def _download_one(mc: str):
            return mc, await self._download_plugin_bundle(mc)

        download_results = await asyncio.gather(
            *[_download_one(mc) for mc in updates_needed],
            return_exceptions=True,
        )

        results = {}
        for item in download_results:
            if isinstance(item, Exception):
                logger.error("Plugin download raised exception: %s", item)
                continue
            module_code, success = item
            results[module_code] = success

            if success:
                logger.info("Plugin %s updated successfully", module_code)
            else:
                logger.error("Failed to update plugin %s", module_code)

        return results


# Phase 22.4: an engine with no plugin bundle (the server answers 404) was
# asked for one again on every load and every update cycle, by every customer
# server.  Remembered for NO_BUNDLE_RETRY_SECONDS per process.
NO_BUNDLE_RETRY_SECONDS = 24 * 3600
_no_bundle_at: Dict[str, float] = {}


def _note_no_bundle(module_code: str) -> None:
    _no_bundle_at[module_code] = time.monotonic()


def _no_bundle_recently(module_code: str) -> bool:
    noted = _no_bundle_at.get(module_code)
    return noted is not None and time.monotonic() - noted < NO_BUNDLE_RETRY_SECONDS
