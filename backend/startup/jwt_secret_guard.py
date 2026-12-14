# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Refuse to start on a published ``jwt_secret`` (ROADMAP 28.28).

``jwt_secret`` signs every login token and, without ``mfa_encryption_key``,
keys the encryption of stored MFA secrets.  A value anyone can read -- the
fixed one in ``sysmanage-dev.yaml.example``, the installers' ``CHANGE_ME...``
placeholder (replaced at install time, but ``|| true`` lets a failed
replacement through, and configs older than that kept it), an earlier
example's default, the docs' ``YOUR_JWT_SECRET`` -- lets anyone sign their
own admin token.  So the server refuses to start on one, after the OpenBAO
overlay so the value checked is the one in force.

Only the explicit development mode (``SYSMANAGE_DEV_MODE=1``,
``backend/config/dev_mode.py``) lets it through, with a warning.  The
published values are kept as SHA-256 digests so this file carries no
credential for secret scanners to flag; a test checks the dev example's own
value is among them.
"""

import hashlib
import logging
import sys
from typing import Optional

from backend.config.dev_mode import DEV_MODE_ENV, dev_mode_enabled
from backend.config.install_secrets import is_placeholder

logger = logging.getLogger(__name__)

# SHA-256 of each jwt_secret value ever published.
PUBLISHED_JWT_SECRET_SHA256 = frozenset(
    {
        # sysmanage-dev.yaml.example
        "c1a14394e5a07de3a0c6ecbf29a7881d106da051f1b4ac68d81f801178a0aadf",
        # the earlier examples' default (api/security.py DEFAULT_JWT_SECRETS)
        "70af2fdabf2dd492b581f59aed2170d1cb902f82d8662220516b87bad52cdbb1",
    }
)


class PublishedJwtSecretError(RuntimeError):
    """The configured jwt_secret is one anyone can read."""


def is_published_jwt_secret(value: Optional[str]) -> bool:
    """True for a placeholder or a value from a published example."""
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    if is_placeholder(text) or text.upper().startswith("YOUR_"):
        return True
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return digest in PUBLISHED_JWT_SECRET_SHA256


def refusal_message(config_path: str, fix_command: str) -> str:
    """The what / whose / numbered-fix text printed when refusing."""
    return (
        "SysManage refused to start: security.jwt_secret is a published "
        f"example value (from {config_path} or OpenBAO).  Anyone who has read "
        "that example can sign their own login tokens for this server.\n"
        "This is a configuration problem on this server, not a bug in "
        "SysManage.\n"
        "To fix it:\n"
        f"  1. Write a new random secret into {config_path}:\n"
        f"       {fix_command}\n"
        "     (or set security.jwt_secret yourself, e.g. to the output of\n"
        '      python3 -c "import secrets; print(secrets.token_urlsafe(48))").\n'
        "     If OpenBAO holds jwt_secret, replace it there as well.\n"
        "  2. Restart the SysManage server.  Everyone is signed out; users who "
        "had set up MFA set it up again unless security.mfa_encryption_key is "
        "set.\n"
        f"  (Development only: {DEV_MODE_ENV}=1 allows the example value.)"
    )


def _fix_command(config_path: str) -> str:
    try:
        from backend.api.security import (  # noqa: PLC0415
            _get_platform_command,
        )

        command = _get_platform_command("--jwt-only")
    except Exception:  # pylint: disable=broad-exception-caught
        command = "sudo python3 scripts/migrate-security-config.py --jwt-only"
    if "--config" not in command:
        command = command.replace(" --jwt-only", f" --config {config_path} --jwt-only")
    return command


def enforce_unique_jwt_secret(jwt_secret: Optional[str], config_path: str) -> None:
    """Raise :class:`PublishedJwtSecretError` on a published secret, unless
    development mode is on (then only warn)."""
    if not is_published_jwt_secret(jwt_secret):
        return
    if dev_mode_enabled():
        logger.warning(
            "security.jwt_secret is a published example value; allowed only "
            "because %s is set.  Never run a reachable server like this.",
            DEV_MODE_ENV,
        )
        return
    message = refusal_message(config_path, _fix_command(config_path))
    logger.critical(message)
    print(message, file=sys.stderr)
    raise PublishedJwtSecretError(message)


def enforce_configured_jwt_secret() -> None:
    """Check the jwt_secret in force now (YAML, after the OpenBAO overlay)."""
    from backend.config import config  # noqa: PLC0415

    security = config.get_config().get("security") or {}
    enforce_unique_jwt_secret(security.get("jwt_secret"), config.CONFIG_PATH)
