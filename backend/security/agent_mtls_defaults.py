# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Agent mutual TLS on by default for new installations (ROADMAP 28.4).

A NEW installation enforces agent client certificates from its first start:
``apply_new_install_defaults`` stores ``agent_mtls_mode = enforced``
server-wide (tenants without their own mode inherit it) and records
``agent_mtls_defaults = "applied"``.  An installation that already has
users, hosts or tenants is marked ``"existing"`` and keeps the mode it had
(``optional`` unless an admin changed it): turning enforcement on under a
running fleet could cut off hosts whose agents are older than 25.10, so that
switch stays with the admin, and the Settings card recommends it.

WHY ENFORCEMENT ON A NEW INSTALLATION CANNOT LOCK HOSTS OUT
---------------------------------------------------------
nginx only passes a client certificate on once the package has written its
agent-mtls snippet, which needs the SysManage CA, which the server creates at
its first start -- after the package's post-install step ran.  Until then no
certificate can arrive, and a host that already holds one would be refused
under enforcement although it did nothing wrong.  So, while this
installation's enforcement came from the default AND no certificate has ever
reached the backend, a connection that presents none is let through on its
host token (logged).  The first valid certificate that arrives proves nginx
asks for them; from then on enforcement is real, for good.  A certificate
that is presented and wrong is refused throughout.  An installation where
the admin chose enforcement is never relaxed this way.
"""

import threading
from datetime import datetime, timezone
from typing import Optional

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.agent_mtls_defaults")

# server_configuration.settings: "applied" (a new installation, enforcement
# switched on) or "existing" (made before this default; its mode is kept).
DEFAULTS_SETTING = "agent_mtls_defaults"
APPLIED = "applied"
EXISTING = "existing"
# When nginx first passed on a valid agent certificate (ISO time).
SEEN_SETTING = "agent_mtls_certificate_seen"
RECOMMENDED_MODE = "enforced"

_seen_lock = threading.Lock()
_seen = {"value": False, "warned": False}


def installation_default() -> Optional[str]:
    """``applied``, ``existing`` or None (not decided yet)."""
    from backend.config import settings_service  # noqa: PLC0415

    value = settings_service.get_setting(DEFAULTS_SETTING)
    return value if value in (APPLIED, EXISTING) else None


def apply_new_install_defaults() -> Optional[str]:
    """Once per installation, at its first start.  Returns what was decided,
    or None when it already was or cannot be told yet."""
    from backend.config import settings_service  # noqa: PLC0415
    from backend.security import agent_mtls  # noqa: PLC0415
    from backend.services import post_quantum  # noqa: PLC0415

    if settings_service.get_setting(DEFAULTS_SETTING) is not None:
        return None
    # The same test the post-quantum defaults use: users, hosts or tenants
    # mean an existing installation; a database it cannot read means "ask
    # again at the next start", never "new".
    existing = post_quantum._existing_installation()  # pylint: disable=W0212
    if existing is None:
        return None
    if existing:
        settings_service.set_setting(DEFAULTS_SETTING, EXISTING)
        logger.info(
            "Agent certificates: existing installation, so the mode stays as it "
            "was; enforcing them is recommended once every host presents one"
        )
        return EXISTING
    if settings_service.get_setting(agent_mtls.MODE_SETTING) is None:
        settings_service.set_setting(agent_mtls.MODE_SETTING, agent_mtls.MODE_ENFORCED)
    settings_service.set_setting(DEFAULTS_SETTING, APPLIED)
    logger.info("Agent certificates: new installation, so they are enforced")
    return APPLIED


def reconcile() -> None:
    """At startup.  Never fatal."""
    try:
        apply_new_install_defaults()
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Agent certificates: new-installation default not applied: %s", error
        )


def certificate_seen() -> bool:
    """Whether nginx has ever passed a valid agent certificate on."""
    if _seen["value"]:
        return True
    from backend.config import settings_service  # noqa: PLC0415

    if settings_service.get_setting(SEEN_SETTING):
        _seen["value"] = True
    return _seen["value"]


def note_certificate_seen() -> None:
    """Record, once, that a valid certificate reached the backend."""
    if _seen["value"]:
        return
    with _seen_lock:
        if _seen["value"]:
            return
        from backend.config import settings_service  # noqa: PLC0415

        if not settings_service.get_setting(SEEN_SETTING):
            settings_service.set_setting(
                SEEN_SETTING, datetime.now(timezone.utc).isoformat()
            )
            logger.info("Agent certificates: nginx passes agent certificates on")
        _seen["value"] = True


def lift_unproven_enforcement(mode: str, verdict: str) -> bool:
    """Whether a refusal for presenting NO certificate is lifted because the
    enforcement is this installation's default and nginx has not been shown
    to ask for certificates yet (see the module docstring)."""
    from backend.security import agent_mtls  # noqa: PLC0415

    if mode != agent_mtls.MODE_ENFORCED or verdict != agent_mtls.NONE:
        return False
    if installation_default() != APPLIED or certificate_seen():
        return False
    if not _seen["warned"]:
        _seen["warned"] = True
        logger.warning(
            "Agent certificates are enforced by default, but nginx has not passed "
            "any certificate on yet (its agent certificate settings are added by "
            "the next package upgrade); accepting the host token alone until it does"
        )
    return True


def new_tenant_settings() -> dict:
    """The settings a tenant created from now on starts with.

    New tenants enforce agent certificates, on existing installations too
    (Bryan, 2026-12-20): a new tenant has no hosts yet, so nothing can be cut
    off, and every agent it enrolls gets a certificate at registration.  Only
    once nginx has been shown to pass certificates on, though: before that an
    enforced tenant would refuse every host it enrolls.  Until then the
    tenant inherits the server-wide mode (logged), as tenants always did.
    """
    from backend.security import agent_mtls  # noqa: PLC0415

    try:
        proven = certificate_seen()
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Agent certificates: new tenant keeps the server mode: %s", error
        )
        return {}
    if not proven:
        logger.info(
            "Agent certificates: new tenant keeps the server-wide mode, because "
            "nginx has not passed an agent certificate on yet"
        )
        return {}
    return {agent_mtls.MODE_SETTING: agent_mtls.MODE_ENFORCED}


def reset_for_tests() -> None:
    """Forget the in-process latch."""
    _seen["value"] = False
    _seen["warned"] = False
