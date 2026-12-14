# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts can take OpenTelemetry and Graylog -- ROADMAP 28.16 G8.

ONE answer, used by the eligibility endpoints (so the UI can disable a
button with the reason) AND by the deploy / attach endpoints (so a refused
host gets a 409 with that same reason instead of the old, false
"requires the Pro+ observability_engine" 503).  Before this the OTEL
eligibility check excluded OpenBSD and NetBSD by name while the engine
builds plans for both, and every Mac was told the engine was missing.

The OTEL platform list is the loaded engine's own
``SUPPORTED_OTEL_PLATFORMS`` when it exports one, so a newer engine that
adds a platform is honored without a server change; otherwise the OSS
copy below (what the engine builds today).  "Engine not loaded" stays a
separate answer (``engine_not_loaded``; the endpoints keep their 503).
"""

from typing import Any, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.services import observability_shim as shim
from backend.services import os_family
from backend.services.platform_refusal import (
    REASON_MECHANISM_UNSUPPORTED,
    REASON_SIDECAR_REQUIRED,
    REASON_UNSUPPORTED_PLATFORM,
    PlatformRefusal,
)

REASON_ENGINE_NOT_LOADED = "engine_not_loaded"

# What observability_engine's otel_platform_spec builds (2026-12).
OSS_OTEL_PLATFORMS: Tuple[str, ...] = (
    "linux_apt",
    "linux_dnf",
    "freebsd",
    "openbsd",
    "netbsd",
    "macos",
    "windows",
)

# Graylog: the BSDs forward with their stock syslogd (no GELF); Windows only
# through the Graylog Sidecar.  macOS has no forwarding plan in the engine.
BSD_GRAYLOG_MECHANISMS = ("syslog_tcp", "syslog_udp")
WINDOWS_GRAYLOG_MECHANISM = "windows_sidecar"


def _engine() -> Any:
    return module_loader.get_module("observability_engine")


def engine_loaded() -> bool:
    """True when the Pro+ observability_engine is loaded (and compatible)."""
    # pylint: disable-next=protected-access
    return shim._engine_or_none() is not None


def supported_otel_platforms() -> Tuple[str, ...]:
    """The engine's own platform list when it exports one, else the OSS copy."""
    engine = _engine()
    platforms = getattr(engine, "SUPPORTED_OTEL_PLATFORMS", None) if engine else None
    if isinstance(platforms, (tuple, list)) and platforms:
        return tuple(str(p) for p in platforms)
    return OSS_OTEL_PLATFORMS


def _os_name(host: Any) -> str:
    identity = os_family.os_family(host)
    return identity.name or (getattr(host, "platform", None) or _("this host"))


def otel_refusal(host: Any, db: Session) -> Optional[PlatformRefusal]:
    """Why OpenTelemetry cannot be deployed to ``host``, or None when it can.

    ``db`` is the tenant session: on Linux the plan token (apt or dnf) is
    read from the host's package inventory.
    """
    # pylint: disable-next=protected-access
    token = shim._detect_otel_platform(host, db)
    if token is not None and token in supported_otel_platforms():
        return None
    name = _os_name(host)
    return PlatformRefusal(
        REASON_UNSUPPORTED_PLATFORM,
        _("OpenTelemetry deployment is not supported on %s yet.") % name,
        name,
    )


def graylog_refusal(
    host: Any, mechanism: Optional[str] = None
) -> Optional[PlatformRefusal]:
    """Why ``host`` cannot be attached to Graylog, or None when it can.

    With no ``mechanism`` the question is "can this host attach at all"
    (the eligibility endpoint); with one it is "can it attach THIS way".
    """
    identity = os_family.os_family(host)
    platform = (getattr(host, "platform", None) or "").strip().lower()
    name = _os_name(host)
    if identity.is_linux or platform == "linux":
        return None
    if identity.is_bsd:
        if mechanism and mechanism not in BSD_GRAYLOG_MECHANISMS:
            return PlatformRefusal(
                REASON_MECHANISM_UNSUPPORTED,
                _(
                    "%s forwards logs to Graylog with its own syslogd, which "
                    "cannot send GELF; choose syslog over TCP or UDP."
                )
                % name,
                name,
            )
        return None
    if identity.family == os_family.WINDOWS:
        if mechanism and mechanism != WINDOWS_GRAYLOG_MECHANISM:
            return PlatformRefusal(
                REASON_SIDECAR_REQUIRED,
                _(
                    "On Windows, logs reach Graylog only through the Graylog "
                    "Sidecar; choose the Windows Sidecar mechanism."
                ),
                name,
            )
        return None
    return PlatformRefusal(
        REASON_UNSUPPORTED_PLATFORM,
        _("Forwarding logs to Graylog is not supported on %s yet.") % name,
        name,
    )


def raise_if_otel_unsupported(host: Any, db: Session) -> None:
    """Raise the 409 refusal when OTEL has no plan for ``host``'s platform."""
    refusal = otel_refusal(host, db)
    if refusal is not None:
        raise refusal
