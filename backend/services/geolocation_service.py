# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Phase 12.7: Host geo-location service.

Standalone module providing IP -> (country, subdivision, city, lat, lon)
lookups via a local MaxMind GeoLite2-City database, with an ipapi.co
fallback when the local DB misses -- only when an admin turned it on.

Designed to be consumed by:
  * the heartbeat handler (per-host public-IP -> geo resolution
    cached on the Host row)
  * the future ``federation_controller_engine`` (cross-site rollup of
    the same geo data)

Privacy / safety:
  * Private / link-local / loopback / reserved IPs short-circuit to
    None -- no upstream lookup, no MaxMind read.  RFC 1918, RFC 6598
    (CGNAT 100.64/10), IPv6 ULA, link-local are all caught here.
  * The per-deployment ``geo_lookup.enabled`` config flag (default
    True) disables the whole chain when False.
  * No host address leaves the server by default: the local GeoLite2
    database is read in-process, and the ipapi.co fallback (which sends
    the address to ipapi.co) is off until an admin turns on
    ``geo_lookup_ipapi_fallback_enabled`` (2026-12-14).
  * No reverse-geocoding of internal IPs ever happens -- those would
    resolve to NAT egress IPs (already known from the site-server row
    in federation contexts) or to garbage.

License:
  * GeoLite2-City is MaxMind's free tier, distributed under
    CC BY-SA 4.0.  Operator supplies a free MaxMind license key via
    ``geo_lookup.maxmind_license_key``; weekly download via
    ``download.maxmind.com`` (the download carries no host address).
    Without a database there is no lookup at all, unless the ipapi.co
    fallback was turned on (1000 req/day free tier; it degrades silently
    to no location when the rate-limit is exhausted).

This module is intentionally standalone (no federation imports,
no Pro+ engine imports) so single-server deployments and federation
deployments consume the same code path.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import shutil
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

from backend.config.config import (
    get_geo_lookup_database_path,
    get_geo_lookup_maxmind_license_key,
    get_geo_lookup_refresh_interval_hours,
    is_geo_lookup_enabled,
    is_geo_lookup_ipapi_fallback_enabled,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Privacy opt-out tag
# ---------------------------------------------------------------------

# A host carrying this tag is excluded from BOTH geo-resolution
# (heartbeat handler skips the MaxMind / ipapi.co lookup) AND the
# world-map endpoint (excluded from /api/hosts/geolocations).  Two
# call-sites import this constant so the name stays in lockstep:
#   * ``backend/api/message_handlers_core.py`` (heartbeat path)
#   * ``backend/api/host.py`` (map endpoint)
# Operators set it by adding the tag named below to a host via the
# Hosts UI / API; no separate config flag required.
NO_GEO_TRACK_TAG = "no_geo_track"


# ---------------------------------------------------------------------
# Public data shape
# ---------------------------------------------------------------------


@dataclass(frozen=True)
class GeoResult:
    """Resolved geographic location for an IP address.

    All optional except ``country_code`` -- the GeoLite2 database always
    has a country mapping even when subdivision / city are unavailable
    (e.g., for satellite-allocated IP blocks).  ``source`` documents
    which backend produced the result for audit / diagnostics.
    """

    country_code: str  # ISO 3166-1 alpha-2, e.g. "US", "DE", "JP"
    subdivision_code: Optional[str]  # ISO 3166-2, e.g. "US-CA", "DE-BY"
    city: Optional[str]  # MaxMind canonical English name
    latitude: Optional[float]
    longitude: Optional[float]
    source: str  # "geolite2" | "ipapi"


# ---------------------------------------------------------------------
# Private IP detection
# ---------------------------------------------------------------------

# RFC 6598 CGNAT block (100.64.0.0/10).  Some Python versions' built-in
# ``ipaddress.IPv4Address.is_private`` doesn't include this range, so we
# check it explicitly.  ULA (fc00::/7) and IPv6 link-local (fe80::/10)
# ARE caught by ``is_private`` / ``is_link_local`` on all supported
# Python versions.
_CGNAT_NETWORK = ipaddress.ip_network(
    "100.64.0.0/10"  # NOSONAR S1313 - RFC 6598 CGNAT constant, not a target
)


def is_internal_ip(ip_str: str) -> bool:
    """True if the IP is a private, link-local, loopback, reserved, or CGNAT address.

    Used to short-circuit lookup for IPs that have no public-internet
    geo meaning.  Per the Phase 12.7 ROADMAP design, internal IPs are
    silently skipped -- they'd resolve to either nonsense or to the
    site-server's NAT egress (already known elsewhere).
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except (ValueError, TypeError):
        # Malformed input -- treat as internal (i.e. skip).  We never
        # forward malformed strings to MaxMind or ipapi.co.
        return True

    if getattr(ip, "scope_id", None):
        # ``2606:4700::1%x?y=1#`` parses (the scope id is free text) and would
        # put a query in the ipapi.co URL; a scope only means anything on a
        # local link anyway (CodeQL py/partial-ssrf, ROADMAP 28.7).
        return True
    if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
        return True
    if ip.is_multicast or ip.is_unspecified:
        return True
    # CGNAT range -- explicit because some stdlib versions miss it.
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return True
    return False


# ---------------------------------------------------------------------
# GeoLite2 reader management
# ---------------------------------------------------------------------


class _GeoLite2ReaderHolder:
    """Thread-safe holder for the open ``geoip2.database.Reader``.

    The reader is opened lazily on first lookup and re-opened after a
    successful background refresh.  All reads go through ``with_reader``
    which yields the current reader under a read-lock; writes (close +
    reopen after refresh) acquire the write-lock.

    geoip2's Reader is documented as thread-safe for concurrent
    ``.city()`` reads, so the read-lock is only needed to guard against
    the writer mid-swap.
    """

    def __init__(self) -> None:
        self._reader = None
        self._reader_path: Optional[str] = None
        self._lock = threading.RLock()

    def get_reader(self):
        """Return the current Reader, opening it if needed.  None if open fails."""
        with self._lock:
            db_path = get_geo_lookup_database_path()
            if self._reader is not None and self._reader_path == db_path:
                return self._reader
            # Open or re-open.
            if self._reader is not None:
                try:
                    self._reader.close()
                except (
                    Exception
                ):  # nosec B110  # best-effort close before reopen; the new Reader replaces it regardless  # pylint: disable=broad-exception-caught
                    pass
                self._reader = None
            if not os.path.isfile(db_path):
                logger.debug(
                    "GeoLite2 database not present at %s; lookups will fall back to ipapi.co",
                    db_path,
                )
                return None
            try:
                import geoip2.database  # noqa: PLC0415

                self._reader = geoip2.database.Reader(db_path)
                self._reader_path = db_path
                logger.info("Opened GeoLite2 database at %s", db_path)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                logger.warning(
                    "Failed to open GeoLite2 database at %s: %s; lookups will fall back to ipapi.co",
                    db_path,
                    exc,
                )
                self._reader = None
                self._reader_path = None
            return self._reader

    def close(self) -> None:
        """Close the current Reader (called from teardown + after refresh)."""
        with self._lock:
            if self._reader is not None:
                try:
                    self._reader.close()
                except (
                    Exception
                ):  # nosec B110  # teardown path; nothing else can recover if close() raises  # pylint: disable=broad-exception-caught
                    pass
                self._reader = None
                self._reader_path = None


_reader_holder = _GeoLite2ReaderHolder()


def _shown(ip_str: str) -> str:
    """``ip_str`` as it may go into a log line: an address in its canonical
    form (digits, dots, colons), never the raw text an agent reported (a
    newline in it would forge a log entry)."""
    try:
        return str(ipaddress.ip_address(ip_str))
    except ValueError:
        return "(not an IP address)"


def _lookup_via_geolite2(ip_str: str) -> Optional[GeoResult]:
    """Resolve ``ip_str`` against the bundled GeoLite2 database.

    Returns None if the DB isn't open, isn't found, or doesn't contain
    a record for the IP (e.g. very new IP allocations not yet in the
    weekly DB drop).  Callers fall back to ipapi.co in that case.
    """
    reader = _reader_holder.get_reader()
    if reader is None:
        return None
    try:
        response = reader.city(ip_str)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # geoip2.errors.AddressNotFoundError is the expected "no record"
        # case; any other exception is a logged miss + fall through.
        if exc.__class__.__name__ != "AddressNotFoundError":
            logger.debug(
                "GeoLite2 lookup error for %s: %s", _shown(ip_str), type(exc).__name__
            )
        return None

    country_code = (response.country.iso_code or "").upper()
    if not country_code:
        # No country at all -> not useful.  Fall through to fallback.
        return None
    subdivision_code: Optional[str] = None
    if response.subdivisions and response.subdivisions.most_specific.iso_code:
        sub = response.subdivisions.most_specific.iso_code.upper()
        subdivision_code = f"{country_code}-{sub}"
    return GeoResult(
        country_code=country_code,
        subdivision_code=subdivision_code,
        city=response.city.name,
        latitude=(
            float(response.location.latitude)
            if response.location.latitude is not None
            else None
        ),
        longitude=(
            float(response.location.longitude)
            if response.location.longitude is not None
            else None
        ),
        source="geolite2",
    )


# ---------------------------------------------------------------------
# ipapi.co fallback
# ---------------------------------------------------------------------

_IPAPI_URL_TEMPLATE = "https://ipapi.co/{ip}/json/"
_IPAPI_TIMEOUT_SECONDS = 5.0

# Phase 22.3.  ipapi.co's free tier is 1,000 lookups a day for the SERVER's
# address: a 429 was treated as one miss and the next host asked straight
# away, and a host whose address resolves to nothing asked again on every
# connect -- a reconnecting fleet behind one NAT is thousands of calls.
# After a 429 nobody asks until Retry-After (an hour without one); an
# address that resolved to nothing is not asked again for MISS_RETRY_SECONDS.
_IPAPI_PAUSE_SECONDS = 3600.0
MISS_RETRY_SECONDS = 6 * 3600.0
_MISS_CACHE_LIMIT = 50_000
_state_lock = threading.Lock()
_ipapi_paused_until = 0.0  # monotonic
_missed_at: dict = {}  # ip -> monotonic time of the last miss


def _pause_ipapi(response) -> None:
    global _ipapi_paused_until  # pylint: disable=global-statement
    try:
        pause = float(response.headers.get("Retry-After", _IPAPI_PAUSE_SECONDS))
    except (TypeError, ValueError):
        pause = _IPAPI_PAUSE_SECONDS
    with _state_lock:
        _ipapi_paused_until = time.monotonic() + max(60.0, pause)
    logger.warning(
        "ipapi.co rate-limited this server (HTTP 429); pausing fallback lookups "
        "for %.0f seconds",
        max(60.0, pause),
    )


def _ipapi_paused() -> bool:
    with _state_lock:
        return time.monotonic() < _ipapi_paused_until


def _recently_missed(ip_str: str) -> bool:
    with _state_lock:
        missed = _missed_at.get(ip_str)
    return missed is not None and time.monotonic() - missed < MISS_RETRY_SECONDS


def _note_miss(ip_str: str) -> None:
    with _state_lock:
        if len(_missed_at) >= _MISS_CACHE_LIMIT:
            _missed_at.clear()  # bounded: forgetting only costs a re-ask
        _missed_at[ip_str] = time.monotonic()


def reset_lookup_backoff() -> None:
    """Forget the pause and the misses (tests, or after a config change)."""
    global _ipapi_paused_until  # pylint: disable=global-statement
    with _state_lock:
        _ipapi_paused_until = 0.0
        _missed_at.clear()


def _lookup_via_ipapi(ip_str: str) -> Optional[GeoResult]:
    """Resolve ``ip_str`` via ipapi.co's free tier.

    Returns None on timeout, network error, rate-limit, or malformed
    response.  Per the ROADMAP, this degrades silently rather than
    raising -- callers treat None as "unknown location" and leave the
    host's geo columns at their previous value (or NULL).
    """
    if not is_geo_lookup_ipapi_fallback_enabled() or _ipapi_paused():
        return None
    try:  # the canonical form: digits, dots and colons only
        canonical = str(ipaddress.ip_address(ip_str))
    except ValueError:
        return None
    url = _IPAPI_URL_TEMPLATE.format(ip=canonical)
    try:
        response = httpx.get(url, timeout=_IPAPI_TIMEOUT_SECONDS)
    except (httpx.RequestError, httpx.TimeoutException) as exc:
        logger.debug(
            "ipapi.co fallback network error for %s: %s", canonical, type(exc).__name__
        )
        return None
    if response.status_code == 429:
        _pause_ipapi(response)
        return None
    if response.status_code != 200:
        # Other non-200s shouldn't normally happen.
        logger.debug(
            "ipapi.co fallback returned HTTP %d for %s", response.status_code, canonical
        )
        return None
    try:
        data = response.json()
    except ValueError:
        return None
    # ipapi.co returns ``error: true`` on rate-limit hits and a few
    # other failures.  Treat as a miss.
    if data.get("error"):
        logger.debug("ipapi.co fallback returned error payload for %s", canonical)
        return None
    country_code = (data.get("country_code") or "").upper()
    if not country_code:
        return None
    region_code = data.get("region_code")
    subdivision_code = f"{country_code}-{region_code.upper()}" if region_code else None
    lat = data.get("latitude")
    lon = data.get("longitude")
    return GeoResult(
        country_code=country_code,
        subdivision_code=subdivision_code,
        city=data.get("city"),
        latitude=float(lat) if lat is not None else None,
        longitude=float(lon) if lon is not None else None,
        source="ipapi",
    )


# ---------------------------------------------------------------------
# Public lookup entrypoint
# ---------------------------------------------------------------------


def lookup_ip(ip_str: str) -> Optional[GeoResult]:
    """Resolve a public IP to (country, subdivision, city, lat, lon).

    Returns None when:
      * geo_lookup is disabled at the deployment level;
      * the input is malformed or an internal-range IP (private,
        loopback, link-local, reserved, CGNAT);
      * both GeoLite2 and ipapi.co miss / fail.

    Callers MUST treat None as "no update" -- do not blank out
    previously-resolved geo columns just because a single lookup
    didn't find anything.

    Lookup chain: GeoLite2 (local, fast, free) -> ipapi.co (network,
    rate-limited).  If ipapi.co is disabled (``geo_lookup.ipapi_fallback_enabled = false``)
    only the local DB is consulted.
    """
    if not is_geo_lookup_enabled():
        return None
    if not ip_str or not isinstance(ip_str, str):
        return None
    ip_str = ip_str.strip()
    if is_internal_ip(ip_str):
        return None

    if _recently_missed(ip_str):
        return None
    result = _lookup_via_geolite2(ip_str) or _lookup_via_ipapi(ip_str)
    if result is None:
        _note_miss(ip_str)
    return result


# ---------------------------------------------------------------------
# GeoLite2 weekly refresh
# ---------------------------------------------------------------------

_MAXMIND_DOWNLOAD_URL = (
    "https://download.maxmind.com/app/geoip_download"
    "?edition_id=GeoLite2-City&license_key={key}&suffix=tar.gz"
)
_DOWNLOAD_TIMEOUT_SECONDS = 300.0  # 75MB on a slow link


# GeoLite2-City is ~75 MB compressed / ~120 MB on disk.  Cap the total
# extracted size well above that so a malformed / malicious tarball can't
# fill the disk (decompression-bomb defense), while still allowing normal
# growth of the real DB.
_MAX_EXTRACT_BYTES = 512 * 1024 * 1024  # 512 MB


def _download_maxmind_tarball(url: str, db_dir: str) -> Optional[str]:
    """Stream the MaxMind tarball to a temp file; return its path or None."""
    try:
        # MaxMind answers the download URL with a 302 to short-lived signed
        # storage; without following it every refresh failed ("HTTP 302;
        # keeping existing DB", production 2026-10-17) and no database ever
        # arrived.  The redirect target carries no license key.
        with httpx.stream(
            "GET", url, timeout=_DOWNLOAD_TIMEOUT_SECONDS, follow_redirects=True
        ) as response:
            if response.status_code != 200:
                logger.warning(
                    "MaxMind download returned HTTP %d; keeping existing DB",
                    response.status_code,
                )
                return None
            with tempfile.NamedTemporaryFile(
                suffix=".tar.gz", dir=db_dir, delete=False
            ) as tmp_tarball:
                for chunk in response.iter_bytes(chunk_size=65536):
                    tmp_tarball.write(chunk)
                return tmp_tarball.name
    except (httpx.RequestError, httpx.TimeoutException) as exc:
        # The exception text can include the request URL -- and with it the
        # license key; log the kind of failure only.
        logger.warning("MaxMind download network error: %s", type(exc).__name__)
        return None


def _safe_extract_tarball(tar: tarfile.TarFile, extract_dir: str) -> bool:
    """Extract ``tar`` into ``extract_dir`` with path-traversal AND total-size
    guards.  Returns False (without extracting) on a suspicious member."""
    base = Path(extract_dir).resolve()
    base_prefix = str(base) + os.sep
    total = 0
    # Apply the PEP 706 ``data`` extraction filter to every ``extract`` on this
    # archive as defense-in-depth on top of the per-member containment check
    # below, and because 3.12+ raises a DeprecationWarning for an unfiltered
    # ``extract`` -- which the test suite (warnings-as-errors) treats as a
    # failure.  Set it on the object rather than passing a per-call ``filter=``
    # keyword, which some static analysers still flag as an unknown argument.
    # ``data_filter`` and the warning both arrived together (PEP 706, 3.12 /
    # backported to 3.8.17+); on an interpreter without it there is nothing to
    # set and no warning to silence, so guard the assignment.
    if hasattr(tarfile, "data_filter"):
        tar.extraction_filter = tarfile.data_filter
    # Extract member-by-member, validating EACH one's resolved path is contained
    # in ``extract_dir`` immediately before extracting it (and refusing regular
    # files past the cumulative size cap).  No ``extractall``.
    for member in tar.getmembers():
        target = os.path.realpath(os.path.join(str(base), member.name))
        if target != str(base) and not target.startswith(base_prefix):
            logger.warning(
                "MaxMind tarball contained suspicious path %s; aborting", member.name
            )
            return False
        total += max(member.size, 0)
        if total > _MAX_EXTRACT_BYTES:
            logger.warning(
                "MaxMind tarball exceeds %d-byte extract cap; aborting",
                _MAX_EXTRACT_BYTES,
            )
            return False
        tar.extract(
            member, extract_dir
        )  # path validated above + data extraction_filter set
    return True


def _locate_mmdb(extract_dir: str) -> Optional[str]:
    """Find the first ``.mmdb`` file under ``extract_dir``."""
    for root, _dirs, files in os.walk(extract_dir):
        for fname in files:
            if fname.endswith(".mmdb"):
                return os.path.join(root, fname)
    return None


def _install_mmdb_from_tarball(tarball_path: str, db_dir: str, db_path: str) -> bool:
    """Extract the tarball and atomically install its ``.mmdb`` at ``db_path``."""
    try:
        with tempfile.TemporaryDirectory(dir=db_dir) as extract_dir:
            # Extraction is size-capped + path-traversal-guarded in
            # _safe_extract_tarball (decompression-bomb / Zip-Slip defense).
            with tarfile.open(tarball_path, "r:gz") as tar:  # NOSONAR S5042
                if not _safe_extract_tarball(tar, extract_dir):
                    return False
            mmdb_path = _locate_mmdb(extract_dir)
            if mmdb_path is None:
                logger.warning(
                    "MaxMind tarball did not contain a .mmdb file; keeping existing DB"
                )
                return False
            # Close the current reader BEFORE the replace so Windows (which
            # can't replace open files) doesn't EACCES.
            _reader_holder.close()
            shutil.move(mmdb_path, db_path)
            logger.info("GeoLite2-City database refreshed to %s", db_path)
            return True
    except (tarfile.TarError, OSError) as exc:
        logger.warning("MaxMind tarball extraction error: %s", exc)
        return False


def refresh_geolite_db() -> bool:  # NOSONAR S3516 - True on success, False on failure
    """Download + install the latest GeoLite2-City DB.  Returns True on success.

    Synchronous (network + filesystem only).  The background-task
    wrapper ``geolite_refresh_service`` below schedules calls to this
    function at the configured interval.

    Atomic-replace semantics: download to a temp file, extract to a
    temp dir, then ``shutil.move`` the .mmdb into place.  A failed
    download / extract leaves the previous DB untouched.
    """
    license_key = get_geo_lookup_maxmind_license_key()
    if not license_key:
        logger.debug("MaxMind license key not configured; skipping GeoLite2 refresh")
        return False

    db_path = get_geo_lookup_database_path()
    db_dir = os.path.dirname(db_path) or "."
    try:
        os.makedirs(db_dir, exist_ok=True)
    except OSError as exc:
        logger.warning("Cannot create GeoLite2 directory %s: %s", db_dir, exc)
        return False

    logger.info("Refreshing GeoLite2-City database from MaxMind")
    tarball_path = _download_maxmind_tarball(
        _MAXMIND_DOWNLOAD_URL.format(key=license_key), db_dir
    )
    if tarball_path is None:
        return False
    try:
        return _install_mmdb_from_tarball(tarball_path, db_dir, db_path)
    finally:
        try:
            os.unlink(tarball_path)
        except OSError:
            pass


def geolite_is_stale() -> bool:
    """True when the GeoLite2 file is missing or older than the refresh
    interval (Phase 22.3: every server start downloaded ~75 MB from MaxMind
    whether the file on disk was a day old or a minute old)."""
    path = get_geo_lookup_database_path()
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return True
    return age >= max(1, get_geo_lookup_refresh_interval_hours() * 3600) * 0.9


async def geolite_refresh_service() -> None:
    """Background task: refresh the GeoLite2 DB at the configured interval.

    Started by the lifecycle hook in ``backend/startup/lifecycle.py``
    (added in a follow-up step).  Runs ``refresh_geolite_db`` then
    sleeps; safe to cancel at any point -- there's no in-flight state
    to recover.

    Skips work entirely (just sleeps) if geo_lookup is disabled or no
    MaxMind license key is configured -- those operators don't want
    weekly downloads they can't use.
    """
    while True:
        try:
            if (
                is_geo_lookup_enabled()
                and get_geo_lookup_maxmind_license_key()
                and geolite_is_stale()
            ):
                # Run the (synchronous) refresh in a thread so we don't
                # block the asyncio event loop for the duration of a
                # 75MB download.
                await asyncio.to_thread(refresh_geolite_db)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            logger.warning("GeoLite2 refresh task iteration failed: %s", exc)
        # Sleep until the next configured refresh window.
        sleep_seconds = max(1, get_geo_lookup_refresh_interval_hours() * 3600)
        await asyncio.sleep(sleep_seconds)
