# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Dynamic module loader for Pro+ Cython modules.

Handles downloading, verification, caching, and dynamic loading
of Pro+ Cython extension modules.
"""

import glob
import hashlib
import importlib.util
import os
import platform
import shutil
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, List

import aiofiles
import aiohttp
from sqlalchemy.orm import sessionmaker

from backend.config.config import get_config
from backend.licensing import engine_compat, engine_restart
from backend.licensing.module_loader_mixin import ModuleLoaderUpdatesMixin
from backend.licensing.module_signature import ModuleSignatureError, verify_module_dir
from backend.licensing.plugin_bundle_loader import PluginBundleLoader
from backend.persistence import db as db_module
from backend.persistence.models import ProPlusModuleCache
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.licensing.module_loader")

# Default modules path
DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"

# Module download timeout in seconds
DOWNLOAD_TIMEOUT = 300

# Version check timeout in seconds
VERSION_CHECK_TIMEOUT = 30


def _extract_bundle_safely(bundle_path: str, dest_root: str, module_code: str) -> bool:
    """Extract a module bundle into ``dest_root``, member by member (NOT
    extractall): each resolved path must stay inside dest_root, and the
    ``data`` filter rejects ../, absolute paths and links.  False (and
    nothing more extracted) at the first member that would escape."""
    with tarfile.open(bundle_path, "r:gz") as tar:
        for member in tar.getmembers():
            target = os.path.realpath(os.path.join(dest_root, member.name))
            if target != dest_root and not target.startswith(dest_root + os.sep):
                logger.error(
                    "Refusing unsafe path %s in bundle for %s",
                    member.name,
                    module_code,
                )
                return False
            tar.extract(member, dest_root, filter="data")
    return True


def platform_key() -> str:
    """The engine platform: ``platform.system()`` lowered, except that a musl
    Linux (Alpine) is ``linux-musl`` -- a glibc engine cannot load there, and
    the license server keeps the two apart (28.25)."""
    system = platform.system().lower()
    if system == "linux" and (
        glob.glob("/lib/ld-musl-*") or not platform.libc_ver()[0]
    ):
        return "linux-musl"
    return system


# Processor names -> the engine build's (Pro+ build-modules.yml lays engines
# out as <platform>/<architecture>/...).  ppc64 is big-endian POWER (OpenBSD
# powerpc64), a different build from little-endian ppc64le.
_ENGINE_ARCHS = {
    "amd64": "x86_64",
    "arm64": "aarch64",
    "riscv": "riscv64",
    "ppc64el": "ppc64le",
    "powerpc64le": "ppc64le",
    "powerpc64": "ppc64",
}


def engine_architecture(system: str) -> str:
    """The engine architecture of this host.  On the BSDs ``uname -m`` is the
    board (NetBSD evbarm, FreeBSD riscv / powerpc), so the processor
    (``uname -p``: aarch64, riscv64, powerpc64le) decides there (28.25)."""
    machine = platform.machine().lower()
    if system in ("freebsd", "openbsd", "netbsd"):
        machine = (platform.processor() or machine).lower()
    return _ENGINE_ARCHS.get(machine, machine)


class ModuleLoader(ModuleLoaderUpdatesMixin):
    """
    Loader for Pro+ Cython modules.

    Handles downloading modules from the license server,
    verifying their integrity, and dynamically loading them.
    """

    def __init__(self):
        self._loaded_modules: Dict[str, Any] = {}
        self._initialized = False
        self._plugin_loader = PluginBundleLoader()
        # Module codes whose last update attempt failed. Operator tooling
        # (sysmanage-migrate) turns a non-empty list into a non-zero exit.
        self.last_update_failures: List[str] = []

    @property
    def loaded_modules(self) -> Dict[str, Any]:
        """Get dictionary of loaded module names to module objects."""
        return self._loaded_modules.copy()

    def _get_modules_path(self) -> str:
        """Get the path for storing downloaded modules."""
        config = get_config()
        license_config = config.get("license", {})
        return license_config.get("modules_path", DEFAULT_MODULES_PATH)

    def _get_download_url(self) -> Optional[str]:
        """Get the base URL for module downloads."""
        config = get_config()
        license_config = config.get("license", {})
        phone_home_url = license_config.get("phone_home_url")
        if phone_home_url:
            return f"{phone_home_url.rstrip('/')}/api/v1/modules/download"
        return None

    def _get_versions_url(self) -> Optional[str]:
        """Get the URL for querying module versions."""
        config = get_config()
        license_config = config.get("license", {})
        phone_home_url = license_config.get("phone_home_url")
        if phone_home_url:
            return f"{phone_home_url.rstrip('/')}/api/v1/modules/versions"
        return None

    def _get_platform_info(self) -> Dict[str, str]:
        """Get current platform information."""
        system = platform_key()
        architecture = engine_architecture(system)

        # Get Python version
        python_version = f"{sys.version_info.major}.{sys.version_info.minor}"

        return {
            "platform": system,
            "architecture": architecture,
            "python_version": python_version,
        }

    def _compute_file_hash(self, file_path: str) -> str:
        """Compute SHA-512 hash of a file."""
        sha512 = hashlib.sha512()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha512.update(chunk)
        return sha512.hexdigest()

    def initialize(self) -> None:
        """Initialize the module loader and ensure modules directory exists."""
        if self._initialized:
            return

        modules_path = self._get_modules_path()
        try:
            Path(modules_path).mkdir(parents=True, exist_ok=True)
            logger.info("Modules directory: %s", modules_path)
        except Exception as e:
            logger.exception("Failed to create modules directory: %s", e)

        self._plugin_loader.initialize()
        self._initialized = True

    async def ensure_module_available(
        self, module_code: str, version: Optional[str] = None
    ) -> bool:
        """
        Ensure a module is downloaded and available for loading.
        Also ensures the corresponding plugin bundle is downloaded.

        Args:
            module_code: The module code (e.g., "health_engine")
            version: Optional specific version (uses "latest" if not specified)

        Returns:
            True if module is available, False otherwise
        """
        if not self._initialized:
            self.initialize()

        module_ok = True

        # For plugin-only modules (proplus_core), skip Cython loading
        if module_code == "proplus_core":
            await self.ensure_plugin_available(module_code)
            return True

        # Check if already loaded
        if module_code not in self._loaded_modules:
            # Check cache first
            cached_path = self._get_cached_module_path(module_code, version)
            if cached_path and os.path.exists(cached_path):
                if self._cached_module_is_authentic(module_code, cached_path):
                    module_ok = self._load_module_from_path(module_code, cached_path)
                else:
                    # Every install that predates module signing has an
                    # unsigned bundle sitting in this cache.  Left alone it
                    # would fail verification forever: the cache row stops a
                    # re-download, so the engine would simply never come back.
                    # Drop it and fetch a signed one -- once, because the
                    # replacement is verified by the same gate.
                    logger.warning(
                        "Cached %s is unsigned or fails verification - "
                        "discarding it and re-downloading",
                        module_code,
                    )
                    self._remove_cached_module(module_code)
                    module_ok = await self._download_and_cache_module(
                        module_code, version
                    )
            else:
                # Download if not cached
                module_ok = await self._download_and_cache_module(module_code, version)

        # Also ensure the plugin bundle is available
        await self.ensure_plugin_available(module_code)

        return module_ok

    def _get_cached_module_path(
        self, module_code: str, version: Optional[str] = None
    ) -> Optional[str]:
        """Get the cached module path from database if available."""
        platform_info = self._get_platform_info()

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                query = session.query(ProPlusModuleCache).filter(
                    ProPlusModuleCache.module_code == module_code,
                    ProPlusModuleCache.platform == platform_info["platform"],
                    ProPlusModuleCache.architecture == platform_info["architecture"],
                    ProPlusModuleCache.python_version
                    == platform_info["python_version"],
                )
                if version:
                    query = query.filter(ProPlusModuleCache.version == version)
                else:
                    # Get latest version
                    query = query.order_by(ProPlusModuleCache.downloaded_at.desc())

                cache_entry = query.first()
                if cache_entry:
                    return cache_entry.file_path
                return None
            except Exception as e:
                logger.exception("Error querying module cache: %s", e)
                return None

    def _cached_module_is_authentic(self, module_code: str, file_path: str) -> bool:
        """Whether a cached module still verifies, WITHOUT loading it.

        Separate from ``_load_module_from_path``'s gate because the caller
        needs to tell "not authentic, re-download" apart from the other
        reasons a load fails (the migration-compatibility gate, say) -- those
        must NOT trigger a re-download.
        """
        try:
            verify_module_dir(
                os.path.dirname(file_path),
                module_code,
                file_path,
                self._get_platform_info(),
            )
            return True
        except ModuleSignatureError as exc:
            logger.warning("Cached %s failed verification: %s", module_code, exc)
            return False

    def _log_failed_download_response(
        self,
        module_code: str,
        url: str,
        status: int,
        platform_info: Dict[str, str],
    ) -> None:
        """Emit the right error log for a non-200 download response."""
        if status == 404:
            # Fatal-for-this-engine and distinct from the benign
            # plugin-bundle 404s: the license server has NO compiled
            # build of this engine for this platform/arch/Python, so the
            # engine cannot load and anything gated on it (orchestrators,
            # ticks, routes) stays disabled.  Name the exact missing
            # target and the remedy so it is actionable, not buried among
            # optional-plugin warnings.
            logger.error(
                "Pro+ ENGINE UNAVAILABLE: '%s' has no build for "
                "%s/%s Python %s on the license server (HTTP 404). "
                "The engine will NOT load and its features are "
                "disabled. Build '%s' for Python %s on the license "
                "server and re-run 'make update'. URL: %s",
                module_code,
                platform_info["platform"],
                platform_info["architecture"],
                platform_info["python_version"],
                module_code,
                platform_info["python_version"],
                url,
            )
        else:
            logger.error(
                "Module download failed for '%s': %s returned %d",
                module_code,
                url,
                status,
            )

    def _verify_downloaded_hash(
        self, temp_path: str, expected_hash: Optional[str]
    ) -> Optional[str]:
        """Compute the temp file's hash, comparing to ``expected_hash``.

        NOT A SECURITY CONTROL.  ``expected_hash`` comes from the
        ``X-Content-SHA512`` header of the very response that carried these
        bytes, so it detects a truncated or corrupted transfer and nothing
        more -- whoever supplies the payload supplies the digest.  It is also
        skipped entirely when the header is absent.  Authenticity is enforced
        by ``module_signature.verify_module_dir`` at load time, against a key
        compiled into this build; this stays only as a cheap early-out that
        avoids extracting an obviously broken download.

        Returns the computed hash on success, or ``None`` (after
        removing the temp file) when a provided hash does not match.
        """
        actual_hash = self._compute_file_hash(temp_path)
        if expected_hash and actual_hash.lower() != expected_hash.lower():
            logger.error(
                "Module hash mismatch: expected %s, got %s",
                expected_hash,
                actual_hash,
            )
            os.remove(temp_path)
            return None
        return actual_hash

    async def _fetch_module_bytes(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self, url, license_key, temp_path, module_code, platform_info
    ):
        """Stream the bundle to ``temp_path``; ``(expected hash, version)`` or
        None.  The license server may answer with a redirect to signed object
        storage (Phase 22.4): followed by hand, so the license key is never
        sent on to the storage host, and the hash and version are read off the
        license server's own response."""
        timeout = aiohttp.ClientTimeout(total=DOWNLOAD_TIMEOUT)
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers={"X-License-Key": license_key},
                                   timeout=timeout, allow_redirects=False) as response:  # fmt: skip
                expected_hash = response.headers.get("X-Content-SHA512")
                version = response.headers.get("X-Module-Version")
                location = response.headers.get("Location")
                if response.status in (301, 302, 303, 307, 308) and location:
                    target = location
                elif response.status == 200:
                    target = None
                    await _stream_to(response, temp_path)
                else:
                    self._log_failed_download_response(
                        module_code, url, response.status, platform_info
                    )
                    return None
            if target is not None:
                if not target.startswith("https://"):
                    logger.error(
                        "Refusing a non-HTTPS module redirect for %s", module_code
                    )
                    return None
                async with session.get(target, timeout=timeout) as stored:
                    if stored.status == 200:
                        await _stream_to(stored, temp_path)
                        return expected_hash, version
                    self._log_failed_download_response(
                        module_code,
                        target.split("?")[0],
                        stored.status,
                        platform_info,
                    )
                # The signed storage link failed (a storage credential without
                # access answered 403 for every engine, 2026-10-06): ask the
                # license server for the bytes itself.  One that predates the
                # header redirects again, and this download fails as before.
                logger.warning(
                    "Retrying %s from the license server directly", module_code
                )
                async with session.get(
                    url,
                    headers={"X-License-Key": license_key, "X-Module-Direct": "1"},
                    timeout=timeout,
                    allow_redirects=False,
                ) as direct:
                    if direct.status != 200:
                        self._log_failed_download_response(
                            module_code, url, direct.status, platform_info
                        )
                        return None
                    await _stream_to(direct, temp_path)
                    return (
                        direct.headers.get("X-Content-SHA512") or expected_hash,
                        direct.headers.get("X-Module-Version") or version,
                    )
        return expected_hash, version

    async def _download_and_cache_module(
        self, module_code: str, version: Optional[str] = None
    ) -> bool:
        """Download a module from the license server and cache it."""
        download_url = self._get_download_url()
        if not download_url:
            logger.warning("No module download URL configured")
            return False

        # Get license key for authentication
        config = get_config()
        license_config = config.get("license", {})
        license_key = license_config.get("key")
        if not license_key:
            logger.warning("No license key configured - cannot download modules")
            return False

        platform_info = self._get_platform_info()
        version_str = version or "latest"

        # Build download URL (license key sent via header)
        url = (
            f"{download_url}/{module_code}/{version_str}/"
            f"{platform_info['platform']}/{platform_info['architecture']}/"
            f"{platform_info['python_version']}"
        )

        modules_path = self._get_modules_path()
        Path(modules_path).mkdir(parents=True, exist_ok=True)
        # Per process (22.2): several server workers may fetch one module at once.
        temp_path = os.path.join(modules_path, f"{module_code}.{os.getpid()}.tmp")

        try:
            fetched = await self._fetch_module_bytes(
                url, license_key, temp_path, module_code, platform_info
            )
            if fetched is None:
                return False
            expected_hash, actual_version = fetched
            actual_version = actual_version or version_str

            # Verify hash if provided
            actual_hash = self._verify_downloaded_hash(temp_path, expected_hash)
            if actual_hash is None:
                return False

            # The download is a single bundle tarball (<code>.so +
            # locales/<lang>/LC_MESSAGES/<code>.mo + metadata.json).  Extract it
            # so locales/ sits beside the .so -- the loader binds each module's
            # gettext catalog from <so_dir>/locales at load time.
            try:
                so_path = self._extract_module_bundle(
                    temp_path,
                    modules_path,
                    module_code,
                    platform_info["python_version"],
                )
            except engine_compat.EngineTooNewError as exc:
                # Built for a newer server: the installed engine stays.
                engine_compat.record_deferred(
                    exc,
                    actual_version,
                    actual_hash,
                    self._get_cached_module_version(module_code),
                )
                return self.is_module_loaded(
                    module_code
                ) or self._load_module_from_path(module_code, exc.live_path)
            if so_path is None:
                return False
            engine_compat.clear_pending_update(module_code)

            # Save to cache database (points at the extracted .so)
            self._save_module_to_cache(
                module_code=module_code,
                version=actual_version,
                platform_info=platform_info,
                file_path=so_path,
                file_hash=actual_hash,
            )

            logger.info(
                "Module downloaded + extracted: %s v%s for %s/%s Python %s",
                module_code,
                actual_version,
                platform_info["platform"],
                platform_info["architecture"],
                platform_info["python_version"],
            )

            # Load the module
            return self._load_module_from_path(module_code, so_path)

        except aiohttp.ClientError as e:
            logger.exception("Module download network error: %s", e)
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return False
        except Exception as e:
            logger.exception("Module download error: %s", e)
            if os.path.exists(temp_path):
                os.remove(temp_path)
            return False

    def _save_module_to_cache(
        self,
        module_code: str,
        version: str,
        platform_info: Dict[str, str],
        file_path: str,
        file_hash: str,
    ) -> None:
        """Save module information to cache database."""
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                # Check for existing entry
                existing = (
                    session.query(ProPlusModuleCache)
                    .filter(
                        ProPlusModuleCache.module_code == module_code,
                        ProPlusModuleCache.version == version,
                        ProPlusModuleCache.platform == platform_info["platform"],
                        ProPlusModuleCache.architecture
                        == platform_info["architecture"],
                        ProPlusModuleCache.python_version
                        == platform_info["python_version"],
                    )
                    .first()
                )

                now = datetime.now(timezone.utc).replace(tzinfo=None)

                if existing:
                    existing.file_path = file_path
                    existing.file_hash = file_hash
                    existing.downloaded_at = now
                else:
                    cache_entry = ProPlusModuleCache(
                        module_code=module_code,
                        version=version,
                        platform=platform_info["platform"],
                        architecture=platform_info["architecture"],
                        python_version=platform_info["python_version"],
                        file_path=file_path,
                        file_hash=file_hash,
                        downloaded_at=now,
                    )
                    session.add(cache_entry)

                session.commit()
            except Exception as e:
                logger.exception("Failed to save module to cache: %s", e)
                session.rollback()

    def _load_module_from_path(self, module_code: str, file_path: str) -> bool:
        """Dynamically load a module from a file path."""
        # Authenticity gate, BEFORE the file is executed.  This is the only
        # chokepoint both paths pass through -- a fresh download and a cache
        # hit -- which is why it lives here rather than in the download path.
        # The old code verified a server-supplied hash on download only (and
        # skipped even that when the header was absent), so a cached engine
        # was re-executed unconditionally on every start.
        try:
            verify_module_dir(
                os.path.dirname(file_path),
                module_code,
                file_path,
                self._get_platform_info(),
            )
        except ModuleSignatureError as exc:
            logger.error("REFUSING to load %s from %s: %s", module_code, file_path, exc)
            return False

        try:
            # Create module spec
            spec = importlib.util.spec_from_file_location(module_code, file_path)
            if spec is None or spec.loader is None:
                logger.error("Failed to create module spec for %s", file_path)
                return False

            # Load the module
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_code] = module
            spec.loader.exec_module(module)
            # What this process now RUNS: a later import from the same file
            # does not replace it, so only a restart loads a newer bundle.
            engine_restart.note_loaded(module_code, file_path, module)

            # Pro+ i18n: give the module a request-language-aware translator
            # bound to its OWN bundled gettext catalog.  The plugin bundle ships
            # locales/<lang>/LC_MESSAGES/<code>.mo alongside the .so, so its
            # strings localize per-request just like core strings.  Opt-in: a
            # module exposes set_translator(fn) only if it has translatable
            # strings; engines without i18n are unaffected.
            self._inject_module_translator(module_code, module, file_path)

            # Migration compatibility gate: if the module declares a minimum
            # OSS alembic revision and the current DB is below it, refuse to
            # expose the module so its plan builders / injected rows don't
            # run against a stale schema.  The incompatibility is recorded
            # in the registry for the UI banner to surface.
            if not self._check_migration_compatibility(module_code, module):
                # Don't expose via _loaded_modules; leave sys.modules entry
                # in place since unloading mid-import can be racy and the
                # registry tells the UI what happened.
                return False

            # Store in loaded modules
            self._loaded_modules[module_code] = module

            logger.info("Module loaded: %s from %s", module_code, file_path)
            return True

        except Exception as e:
            logger.exception("Failed to load module %s: %s", module_code, e)
            return False

    def _extract_module_bundle(
        self, bundle_path: str, modules_path: str, module_code: str, pyver: str
    ) -> Optional[str]:
        """Extract a ``.tar.gz`` bundle (``<code>.so`` + ``locales/`` + metadata)
        into a per-version dir; return the compiled module path.  Staged into a
        sibling ``<dir>.incoming`` and only swapped into the live dir once it
        holds a compiled module, so a corrupt/truncated/wrong-format download
        leaves a previously-working install intact instead of wiping it.
        Path-traversal-safe.  Returns None on any failure."""
        module_dir = os.path.join(modules_path, f"{module_code}_{pyver}")
        staging_dir = f"{module_dir}.incoming.{os.getpid()}"  # per worker (22.2)
        try:
            # Stage into a sibling dir; the live module_dir is untouched until swap.
            shutil.rmtree(staging_dir, ignore_errors=True)
            os.makedirs(staging_dir, exist_ok=True)
            dest_root = os.path.realpath(staging_dir)
            if not _extract_bundle_safely(bundle_path, dest_root, module_code):
                return None
            compiled = [
                n
                for n in sorted(os.listdir(staging_dir))
                if n.endswith((".so", ".pyd"))
            ]
            if not compiled:
                logger.error(
                    "No compiled module (.so/.pyd) in bundle for %s", module_code
                )
                return None
            # AUTHENTICITY BEFORE THE SWAP, not after.
            #
            # This used to gate the swap on structure alone ("it contains a
            # .so") and leave signature checking to load time -- i.e. AFTER the
            # live directory had already been overwritten. A bundle that failed
            # verification therefore destroyed a working install and left an
            # unloadable one in its place, which is the exact opposite of this
            # function's stated contract.
            #
            # Observed 2026-08-29: a routine `make migrate` pulled unsigned
            # pre-signing builds over five working engines; alerting_engine went
            # from a loading 1.0.19 to an unloadable 1.0.8 and the feature
            # simply vanished.
            try:
                verify_module_dir(
                    staging_dir,
                    module_code,
                    os.path.join(staging_dir, compiled[0]),
                    self._get_platform_info(),
                )
            except ModuleSignatureError as exc:
                logger.error(
                    "REFUSING to install %s: %s. The existing install is left "
                    "untouched.",
                    module_code,
                    exc,
                )
                return None
            # Too new for this server (a revision it does not ship)?  Raises,
            # leaving the installed engine in place (engine_compat).
            engine_compat.refuse_if_too_new(
                os.path.join(staging_dir, compiled[0]),
                module_code,
                module_dir,
                self._get_alembic_cfg_path(),
            )
            # Bundle is good -- atomically swap in: move the live dir aside (rename
            # onto a non-empty POSIX dir fails), then restore on failure.
            backup_dir = f"{module_dir}.old.{os.getpid()}"
            shutil.rmtree(backup_dir, ignore_errors=True)
            had_existing = os.path.exists(module_dir)
            if had_existing:
                try:
                    os.rename(module_dir, backup_dir)
                except FileNotFoundError:  # another worker moved it first
                    had_existing = False
            try:
                os.rename(staging_dir, module_dir)
            except OSError:
                # Another worker swapped in the same bundle a moment earlier
                # (22.2: workers start together): use theirs.
                theirs = os.path.join(module_dir, compiled[0])
                if os.path.exists(theirs):
                    shutil.rmtree(backup_dir, ignore_errors=True)
                    return theirs
                if had_existing:
                    os.rename(backup_dir, module_dir)
                raise
            shutil.rmtree(backup_dir, ignore_errors=True)
            return os.path.join(module_dir, compiled[0])
        except (tarfile.TarError, OSError) as exc:
            logger.exception("Failed to extract module bundle %s: %s", module_code, exc)
            return None
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)
            if os.path.exists(bundle_path):
                os.remove(bundle_path)

    def _inject_module_translator(
        self, module_code: str, module: Any, file_path: str
    ) -> None:
        """Bind a Pro+ module's ``_`` to its own bundled gettext catalog.

        The plugin bundle places ``locales/`` next to the ``.so``; we point a
        per-module, request-language-aware translator at it.  No-op (and never
        raises) for modules without translatable strings (no ``set_translator``)
        or without a bundled catalog (the translator falls back to English)."""
        set_translator = getattr(module, "set_translator", None)
        if not callable(set_translator):
            return
        try:
            from backend.i18n import module_translation  # noqa: PLC0415

            locales_dir = os.path.join(os.path.dirname(file_path), "locales")
            set_translator(module_translation(module_code, locales_dir))
            logger.debug(
                "Bound i18n catalog for module %s (locales=%s)",
                module_code,
                locales_dir,
            )
        except Exception as exc:  # never let i18n wiring break module load
            logger.warning(
                "Could not bind i18n catalog for module %s: %s", module_code, exc
            )

    def _check_migration_compatibility(self, module_code: str, module: Any) -> bool:
        """Return True if module is compatible with current OSS schema, False otherwise.

        On incompatibility, records the entry in the migration_compat registry
        so the UI can show a banner.  On any internal error we fail-open
        (return True) to avoid breaking deployments that don't have an
        alembic config available -- the schema mismatch will surface as a
        runtime error instead.
        """
        try:
            get_module_info = getattr(module, "get_module_info", None)
            if not callable(get_module_info):
                return True
            module_info = get_module_info()
            if not isinstance(module_info, dict):
                return True
            if "min_oss_alembic_revision" not in module_info:
                return True

            # pylint: disable=import-outside-toplevel
            from backend.licensing.migration_compat import check_module_compatibility

            session_local = sessionmaker(
                autocommit=False, autoflush=False, bind=db_module.get_engine()
            )
            with session_local() as session:
                incompat = check_module_compatibility(
                    module_code=module_code,
                    module_info=module_info,
                    session=session,
                    alembic_cfg_path=self._get_alembic_cfg_path(),
                )
                return incompat is None
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning(
                "Migration compatibility check failed for %s; assuming compatible: %s",
                module_code,
                exc,
            )
            return True

    def _get_alembic_cfg_path(self) -> str:
        """Locate alembic.ini relative to the repo root."""
        # repo root = backend/licensing/module_loader.py -> ../../alembic.ini
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.normpath(os.path.join(here, "..", "..", "alembic.ini"))

    def is_module_loaded(self, module_code: str) -> bool:
        """Check if a module is currently loaded."""
        return module_code in self._loaded_modules

    def get_module(self, module_code: str) -> Optional[Any]:
        """
        Get a loaded module by its code.

        Args:
            module_code: The module code

        Returns:
            The loaded module object, or None if not loaded
        """
        return self._loaded_modules.get(module_code)

    def unload_module(self, module_code: str) -> bool:
        """
        Unload a module.

        Args:
            module_code: The module code

        Returns:
            True if module was unloaded, False if not loaded
        """
        if module_code in self._loaded_modules:
            del self._loaded_modules[module_code]
            if module_code in sys.modules:
                del sys.modules[module_code]
            logger.info("Module unloaded: %s", module_code)
            return True
        return False

    def get_loaded_module_info(self) -> Dict[str, dict]:
        """Get information about all loaded modules."""
        result = {}
        for code, module in self._loaded_modules.items():
            result[code] = {
                "loaded": True,
                "version": getattr(module, "__version__", "unknown"),
                "file": getattr(module, "__file__", "unknown"),
            }
        return result

    def _get_cached_module_version(self, module_code: str) -> Optional[str]:
        """Get the cached version of a module from the database."""
        platform_info = self._get_platform_info()

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entry = (
                    session.query(ProPlusModuleCache)
                    .filter(
                        ProPlusModuleCache.module_code == module_code,
                        ProPlusModuleCache.platform == platform_info["platform"],
                        ProPlusModuleCache.architecture
                        == platform_info["architecture"],
                        ProPlusModuleCache.python_version
                        == platform_info["python_version"],
                    )
                    .order_by(ProPlusModuleCache.downloaded_at.desc())
                    .first()
                )
                if cache_entry:
                    return cache_entry.version
                return None
            except Exception as e:
                logger.exception("Error querying cached module version: %s", e)
                return None

    def _get_cached_module_hash(self, module_code: str) -> Optional[str]:
        """Get the cached file hash of a module from the database."""
        platform_info = self._get_platform_info()

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entry = (
                    session.query(ProPlusModuleCache)
                    .filter(
                        ProPlusModuleCache.module_code == module_code,
                        ProPlusModuleCache.platform == platform_info["platform"],
                        ProPlusModuleCache.architecture
                        == platform_info["architecture"],
                        ProPlusModuleCache.python_version
                        == platform_info["python_version"],
                    )
                    .order_by(ProPlusModuleCache.downloaded_at.desc())
                    .first()
                )
                if cache_entry:
                    return cache_entry.file_hash
                return None
            except Exception as e:
                logger.exception("Error querying cached module hash: %s", e)
                return None

    def _remove_cached_module(self, module_code: str) -> None:
        """Remove a module from the local cache (file and database record)."""
        platform_info = self._get_platform_info()

        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )

        with session_local() as session:
            try:
                cache_entries = (
                    session.query(ProPlusModuleCache)
                    .filter(
                        ProPlusModuleCache.module_code == module_code,
                        ProPlusModuleCache.platform == platform_info["platform"],
                        ProPlusModuleCache.architecture
                        == platform_info["architecture"],
                        ProPlusModuleCache.python_version
                        == platform_info["python_version"],
                    )
                    .all()
                )

                for entry in cache_entries:
                    # Remove the file
                    if entry.file_path and os.path.exists(entry.file_path):
                        try:
                            os.remove(entry.file_path)
                            logger.debug("Removed cached file: %s", entry.file_path)
                        except OSError as e:
                            logger.warning(
                                "Failed to remove file %s: %s", entry.file_path, e
                            )

                    # Remove the database record
                    session.delete(entry)

                session.commit()
                logger.debug("Removed cache entries for module %s", module_code)

            except Exception as e:
                logger.exception(
                    "Failed to remove cached module %s: %s", module_code, e
                )
                session.rollback()


# Global module loader instance
module_loader = ModuleLoader()


async def _stream_to(response, path: str) -> None:
    async with aiofiles.open(path, "wb") as f:
        async for chunk in response.content.iter_chunked(8192):
            await f.write(chunk)
