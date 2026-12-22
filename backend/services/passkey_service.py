# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Passkeys (WebAuthn / FIDO2): the ceremonies.

Built on py_webauthn.  What this module decides, and the library does not:

* The relying party is the console's configured public address
  (``webui.public_url``, or the derived one; see backend/config/public_url.py):
  its host name is the RP ID and its scheme://host[:port] the one origin a
  response may come from.  Nothing the browser sends chooses either, so a
  look-alike site's responses are refused and the server works the same
  behind nginx.
* User verification is required in every ceremony (a PIN, fingerprint or
  face on the authenticator), which is what lets a passkey count as both
  factors for a passwordless sign-in.
* Attestation is not asked for (privacy); when an authenticator volunteers
  one, its format and object are recorded with the credential.
* Challenges are single use, short lived and bound: stored in the database
  (any worker can finish a ceremony another started), claimed with a
  conditional UPDATE before the answer is checked, and tied to the user and,
  for the second factor, to the sign-in's MFA-pending token.
* Signature counters: a counter that does not move forward on a key that
  counts means two copies of the key exist.  The library refuses such an
  answer without saying why; here the counter is checked after the
  signature, so only a holder of the private key can trip it, and the
  passkey is then disabled (``PasskeyCloned``).
"""

import base64
import ipaddress
import json
import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from sqlalchemy import update
from sqlalchemy.orm import Session

# py_webauthn.  A platform that does not package it yet (pkgsrc) still runs
# the server; passkeys are then reported unavailable ("library_missing").
try:
    import webauthn
    from webauthn.helpers import structs as wa_structs
    from webauthn.helpers.exceptions import WebAuthnException
except ImportError:  # pragma: no cover - exercised on pkgsrc only
    webauthn = None  # pylint: disable=invalid-name
    wa_structs = None  # pylint: disable=invalid-name
    WebAuthnException = RuntimeError  # pylint: disable=invalid-name

from backend.config import config
from backend.config.public_url import build_public_base_url
from backend.persistence.models import (
    PURPOSE_PASSWORDLESS,
    PURPOSE_REGISTER,
    UserPasskey,
    WebAuthnChallenge,
)

logger = logging.getLogger(__name__)

# The browser's own timeout (a hint), and how long the server keeps the
# challenge: a little longer, for the round trip.
CEREMONY_TIMEOUT_MS = 120_000
CHALLENGE_TTL = timedelta(seconds=180)
# Passwordless challenges are handed out before anyone is known; past this
# many live ones the server refuses new ones rather than fill its table.
MAX_LIVE_ANONYMOUS_CHALLENGES = 2000
# Consumed or expired challenges are deleted after this long.
_CHALLENGE_KEEP = timedelta(hours=1)
NAME_MAX = 100


class PasskeyError(Exception):
    """A ceremony answer that is refused.  ``reason`` is a stable code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class PasskeyCloned(PasskeyError):
    """The signature was good but the counter went backwards: a cloned key."""

    def __init__(self, passkey: UserPasskey, stored: int, received: int):
        super().__init__("cloned")
        self.passkey = passkey
        self.stored = stored
        self.received = received


@dataclass(frozen=True)
class RelyingParty:
    """Who the passkeys belong to: derived from configuration only."""

    rp_id: str
    origin: str
    secure: bool
    problem: Optional[str]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _b64(raw: bytes) -> str:
    """base64url without padding (the WebAuthn JSON encoding)."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _console_base_url() -> str:
    from backend.api.password_reset import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        get_dynamic_hostname,
    )

    return build_public_base_url(config.get_config(), get_dynamic_hostname)


def relying_party() -> RelyingParty:
    """The RP ID and origin, from the console's configured public address.

    ``problem`` names why browsers will refuse passkeys here (None when they
    will not): the address is plain http on a host other than localhost (not
    a secure context), or an IP address (not a valid RP ID); or the server
    itself cannot (py_webauthn is not installed).
    """
    parts = urlsplit(_console_base_url())
    host = (parts.hostname or "").lower()
    scheme = (parts.scheme or "").lower()
    origin = f"{scheme}://{parts.netloc.lower()}"
    is_local = host == "localhost" or host.endswith(".localhost")
    problem = None
    if webauthn is None:
        problem = "library_missing"
    elif not host:
        problem = "no_host"
    elif _is_ip_literal(host):
        problem = "ip_address"
    elif scheme != "https" and not is_local:
        problem = "not_https"
    return RelyingParty(
        rp_id=host,
        origin=origin,
        secure=problem is None,
        problem=problem,
    )


def require_relying_party() -> RelyingParty:
    """The relying party, or ``PasskeyError("unavailable")``."""
    party = relying_party()
    if party.problem is not None:
        raise PasskeyError("unavailable")
    return party


def user_handle(user) -> bytes:
    """The WebAuthn user handle: the account's random id, never its email."""
    return user.id.bytes


# ---------------------------------------------------------------------
# Challenges
# ---------------------------------------------------------------------


def _purge_challenges(db: Session, now: datetime) -> None:
    db.query(WebAuthnChallenge).filter(
        WebAuthnChallenge.expires_at < now - _CHALLENGE_KEEP
    ).delete(synchronize_session=False)


def issue_challenge(
    db: Session,
    purpose: str,
    user_id=None,
    pending_jti: Optional[str] = None,
) -> Tuple[WebAuthnChallenge, bytes]:
    """Store a fresh random challenge for one ceremony; the caller commits."""
    now = _now()
    _purge_challenges(db, now)
    if user_id is None:
        live = (
            db.query(WebAuthnChallenge)
            .filter(
                WebAuthnChallenge.user_id.is_(None),
                WebAuthnChallenge.consumed_at.is_(None),
                WebAuthnChallenge.expires_at > now,
            )
            .count()
        )
        if live >= MAX_LIVE_ANONYMOUS_CHALLENGES:
            raise PasskeyError("busy")
    raw = secrets.token_bytes(32)
    row = WebAuthnChallenge(
        user_id=user_id,
        purpose=purpose,
        challenge=_b64(raw),
        pending_jti=pending_jti,
        created_at=now,
        expires_at=now + CHALLENGE_TTL,
    )
    db.add(row)
    db.flush()
    return row, raw


def claim_challenge(
    db: Session,
    challenge_id: str,
    purpose: str,
    user_id=None,
    pending_jti: Optional[str] = None,
) -> bytes:
    """Spend the challenge ``challenge_id`` and return its bytes.

    It must be live, unspent and issued for this ``purpose`` (and this user
    and pending token when given).  One conditional UPDATE marks it spent,
    so of two requests carrying it only one gets it.  Spent BEFORE the
    answer is checked: a wrong answer burns it too.  Raises
    ``PasskeyError("challenge")`` otherwise.
    """
    try:
        key = uuid.UUID(str(challenge_id))
    except (TypeError, ValueError) as exc:
        raise PasskeyError("challenge") from exc
    now = _now()
    conditions = [
        WebAuthnChallenge.id == key,
        WebAuthnChallenge.purpose == purpose,
        WebAuthnChallenge.consumed_at.is_(None),
        WebAuthnChallenge.expires_at > now,
    ]
    if user_id is None:
        conditions.append(WebAuthnChallenge.user_id.is_(None))
    else:
        conditions.append(WebAuthnChallenge.user_id == user_id)
    if pending_jti is not None:
        conditions.append(WebAuthnChallenge.pending_jti == pending_jti)
    row = db.query(WebAuthnChallenge).filter(*conditions).first()
    if row is None:
        raise PasskeyError("challenge")
    result = db.execute(
        update(WebAuthnChallenge)
        .where(*conditions)
        .values(consumed_at=now)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise PasskeyError("challenge")
    return _unb64(row.challenge)


# ---------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------


def list_passkeys(db: Session, user_id, include_disabled: bool = True):
    """The user's passkeys, oldest first."""
    query = db.query(UserPasskey).filter(UserPasskey.user_id == user_id)
    if not include_disabled:
        query = query.filter(UserPasskey.disabled_at.is_(None))
    return query.order_by(UserPasskey.created_at).all()


def active_passkeys(db: Session, user_id) -> List[UserPasskey]:
    """The passkeys the user can sign in with (not disabled)."""
    return list_passkeys(db, user_id, include_disabled=False)


def has_passkey(db: Session, user_id) -> bool:
    return (
        db.query(UserPasskey.id)
        .filter(UserPasskey.user_id == user_id, UserPasskey.disabled_at.is_(None))
        .first()
        is not None
    )


def has_any_passkey(db: Session, user_id) -> bool:
    """Any passkey at all, disabled ones included.  A disabled (cloned) key
    still means the account has a second factor: disabling it must not let
    the password alone sign in."""
    return (
        db.query(UserPasskey.id).filter(UserPasskey.user_id == user_id).first()
        is not None
    )


def _transports(passkey: UserPasskey) -> list:
    out = []
    for value in passkey.transports or []:
        try:
            out.append(wa_structs.AuthenticatorTransport(value))
        except ValueError:
            continue
    return out


def _descriptors(passkeys) -> list:
    return [
        wa_structs.PublicKeyCredentialDescriptor(
            id=_unb64(p.credential_id), transports=_transports(p) or None
        )
        for p in passkeys
    ]


def _as_dict(options) -> Dict[str, Any]:
    return json.loads(webauthn.options_to_json(options))


def registration_options(db: Session, user, rp_name: str) -> Tuple[str, Dict[str, Any]]:
    """Options for ``navigator.credentials.create`` and the challenge id."""
    party = require_relying_party()
    row, raw = issue_challenge(db, PURPOSE_REGISTER, user_id=user.id)
    display = " ".join(
        part for part in (user.first_name, user.last_name) if part
    ).strip()
    options = webauthn.generate_registration_options(
        rp_id=party.rp_id,
        rp_name=rp_name or "SysManage",
        user_name=user.userid,
        user_id=user_handle(user),
        user_display_name=display or user.userid,
        challenge=raw,
        timeout=CEREMONY_TIMEOUT_MS,
        attestation=wa_structs.AttestationConveyancePreference.NONE,
        authenticator_selection=wa_structs.AuthenticatorSelectionCriteria(
            resident_key=wa_structs.ResidentKeyRequirement.PREFERRED,
            user_verification=wa_structs.UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_descriptors(list_passkeys(db, user.id)),
    )
    body = _as_dict(options)
    # Ask the browser whether the credential is discoverable (a passkey that
    # can sign in without the email).
    body["extensions"] = {"credProps": True}
    return str(row.id), body


def _discoverable(credential: Dict[str, Any]) -> Optional[bool]:
    """The browser's credProps answer (informational: the client says it)."""
    results = credential.get("clientExtensionResults")
    props = results.get("credProps") if isinstance(results, dict) else None
    value = props.get("rk") if isinstance(props, dict) else None
    return value if isinstance(value, bool) else None


def clean_name(name: Optional[str]) -> str:
    """A passkey name: printable, trimmed, at most ``NAME_MAX`` characters."""
    text = "".join(ch for ch in (name or "") if ch.isprintable()).strip()
    if not text:
        raise PasskeyError("name")
    return text[:NAME_MAX]


def verify_registration(
    db: Session,
    user,
    challenge_id: str,
    credential: Dict[str, Any],
    name: str,
) -> UserPasskey:
    """Check a ``create`` answer and store the new passkey; the caller commits."""
    label = clean_name(name)
    party = require_relying_party()
    expected = claim_challenge(db, challenge_id, PURPOSE_REGISTER, user_id=user.id)
    if not isinstance(credential, dict):
        raise PasskeyError("invalid")
    try:
        parsed = webauthn.helpers.parse_registration_credential_json(credential)
        verified = webauthn.verify_registration_response(
            credential=parsed,
            expected_challenge=expected,
            expected_rp_id=party.rp_id,
            expected_origin=party.origin,
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        logger.info("Passkey registration refused for %s: %s", user.id, exc)
        raise PasskeyError("invalid") from exc
    credential_id = _b64(verified.credential_id)
    if (
        db.query(UserPasskey.id)
        .filter(UserPasskey.credential_id == credential_id)
        .first()
    ):
        raise PasskeyError("duplicate")
    fmt = getattr(verified.fmt, "value", str(verified.fmt))
    passkey = UserPasskey(
        user_id=user.id,
        name=label,
        credential_id=credential_id,
        public_key=_b64(verified.credential_public_key),
        sign_count=int(verified.sign_count or 0),
        transports=[t.value for t in (parsed.response.transports or [])],
        aaguid=verified.aaguid or None,
        attestation_format=fmt,
        attestation_object=(
            _b64(verified.attestation_object) if fmt != "none" else None
        ),
        backup_eligible=getattr(verified.credential_device_type, "value", "")
        == "multi_device",
        backed_up=bool(verified.credential_backed_up),
        discoverable=_discoverable(credential),
        created_at=_now(),
    )
    db.add(passkey)
    db.flush()
    return passkey


def authentication_options(
    db: Session,
    purpose: str,
    user=None,
    pending_jti: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Options for ``navigator.credentials.get`` and the challenge id.

    With a ``user`` (the second factor) the browser is told which of the
    user's passkeys to use; without one (passwordless) it offers whatever
    discoverable passkey it holds for this site.
    """
    party = require_relying_party()
    row, raw = issue_challenge(
        db,
        purpose,
        user_id=user.id if user is not None else None,
        pending_jti=pending_jti,
    )
    allow = _descriptors(active_passkeys(db, user.id)) if user is not None else []
    options = webauthn.generate_authentication_options(
        rp_id=party.rp_id,
        challenge=raw,
        timeout=CEREMONY_TIMEOUT_MS,
        allow_credentials=allow,
        user_verification=wa_structs.UserVerificationRequirement.REQUIRED,
    )
    return str(row.id), _as_dict(options)


def find_credential(db: Session, credential: Dict[str, Any]) -> Tuple[Any, UserPasskey]:
    """Parse a ``get`` answer and find the passkey it names.

    Raises ``PasskeyError("unknown")`` for a credential this server does not
    have and ``PasskeyError("disabled")`` for one that was disabled.
    """
    if webauthn is None:
        raise PasskeyError("unavailable")
    if not isinstance(credential, dict):
        raise PasskeyError("invalid")
    try:
        parsed = webauthn.helpers.parse_authentication_credential_json(credential)
    except WebAuthnException as exc:
        raise PasskeyError("invalid") from exc
    passkey = (
        db.query(UserPasskey)
        .filter(UserPasskey.credential_id == _b64(parsed.raw_id))
        .first()
    )
    if passkey is None:
        raise PasskeyError("unknown")
    if passkey.disabled_at is not None:
        raise PasskeyError("disabled")
    return parsed, passkey


def _check_counter(passkey: UserPasskey, received: int) -> None:
    stored = int(passkey.sign_count or 0)
    if (received > 0 or stored > 0) and received <= stored:
        raise PasskeyCloned(passkey, stored, received)


def verify_assertion(
    db: Session,
    parsed,
    passkey: UserPasskey,
    expected_challenge: bytes,
) -> None:
    """Check a ``get`` answer for ``passkey``; updates its counter and use.

    The counter is passed to the library as 0 so that the library checks the
    signature, origin, RP ID and user verification and nothing else; the
    counter is checked here afterwards (see the module docstring).
    """
    party = require_relying_party()
    try:
        verified = webauthn.verify_authentication_response(
            credential=parsed,
            expected_challenge=expected_challenge,
            expected_rp_id=party.rp_id,
            expected_origin=party.origin,
            credential_public_key=_unb64(passkey.public_key),
            credential_current_sign_count=0,
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        logger.info("Passkey assertion refused for passkey %s: %s", passkey.id, exc)
        raise PasskeyError("invalid") from exc
    received = int(verified.new_sign_count or 0)
    _check_counter(passkey, received)
    passkey.sign_count = received
    passkey.backed_up = bool(verified.credential_backed_up)
    passkey.last_used_at = _now()


def disable_cloned(db: Session, passkey: UserPasskey) -> None:
    """Disable a passkey whose counter went backwards; the caller commits."""
    passkey.disabled_at = _now()
    passkey.disabled_reason = "cloned"
    db.add(passkey)


def user_handle_matches(parsed, user) -> bool:
    """For a passwordless answer: the user handle, when the authenticator
    returned one, must be the account's."""
    handle = getattr(parsed.response, "user_handle", None)
    return handle is None or bytes(handle) == user_handle(user)


__all__ = [
    "PURPOSE_PASSWORDLESS",
    "PasskeyCloned",
    "PasskeyError",
    "RelyingParty",
    "active_passkeys",
    "authentication_options",
    "claim_challenge",
    "clean_name",
    "disable_cloned",
    "find_credential",
    "has_any_passkey",
    "has_passkey",
    "issue_challenge",
    "list_passkeys",
    "registration_options",
    "relying_party",
    "user_handle_matches",
    "verify_assertion",
    "verify_registration",
]
