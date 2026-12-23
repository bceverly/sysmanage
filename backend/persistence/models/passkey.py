# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Passkey (WebAuthn / FIDO2) models.

Three tables, all beside the user and the other second-factor tables
(server-global: sign-in is not per tenant):

  user_passkey
      One row per registered passkey or security key: the credential id,
      its public key (COSE), the signature counter, what the authenticator
      said about itself (AAGUID, attestation format, backup flags) and the
      name the user gave it.  ``disabled_at`` is set when the counter shows
      the key was cloned; a disabled passkey is never accepted again.

  webauthn_challenge
      A challenge handed to the browser for one ceremony (register, second
      factor, passwordless sign-in).  Single use (``consumed_at``, claimed
      with a conditional UPDATE), short-lived (``expires_at``) and bound to
      the user and, for the second factor, to the MFA-pending token.

  user_passkey_preference
      The user's own choice to sign in with a passkey alone (passwordless),
      and when an administrator last restarted the user's grace period.
      Absent means "no" and "never".
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    String,
    Text,
)

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

_USER_FK = "user.id"

# Ceremony kinds a challenge is issued for.
PURPOSE_REGISTER = "register"
PURPOSE_SECOND_FACTOR = "second_factor"
PURPOSE_PASSWORDLESS = "passwordless"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class UserPasskey(Base):
    """A passkey or security key registered to a user."""

    __tablename__ = "user_passkey"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        GUID(), ForeignKey(_USER_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(100), nullable=False)
    # base64url of the raw credential id (at most 1023 bytes -> 1364 chars).
    credential_id = Column(String(1400), nullable=False, unique=True)
    # base64url of the COSE public key.
    public_key = Column(Text, nullable=False)
    sign_count = Column(BigInteger, nullable=False, default=0)
    # Transports the browser reported ("usb", "nfc", "ble", "internal",
    # "hybrid"); handed back in allowCredentials so the browser knows where
    # to look.
    transports = Column(JSON, nullable=False, default=list)
    aaguid = Column(String(36), nullable=True)
    # "none" unless the authenticator volunteered an attestation; the raw
    # attestation object is kept only then (never asked for: privacy).
    attestation_format = Column(String(32), nullable=True)
    attestation_object = Column(Text, nullable=True)
    # Whether the credential may be synced (backup eligible) and is synced.
    backup_eligible = Column(Boolean, nullable=False, default=False)
    backed_up = Column(Boolean, nullable=False, default=False)
    # True when the browser said the credential is discoverable (a passkey
    # that can sign in without typing the email).
    discoverable = Column(Boolean, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow)
    last_used_at = Column(DateTime, nullable=True)
    # Set when the signature counter went backwards (a cloned key): the
    # passkey is refused from then on.
    disabled_at = Column(DateTime, nullable=True)
    disabled_reason = Column(String(40), nullable=True)

    def __repr__(self):
        return f"<UserPasskey(user_id={self.user_id}, name={self.name!r})>"

    def to_dict(self) -> dict:
        return {
            "id": str(self.id),
            "name": self.name,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "last_used_at": (
                self.last_used_at.isoformat() if self.last_used_at else None
            ),
            "transports": list(self.transports or []),
            "aaguid": self.aaguid,
            "attestation_format": self.attestation_format,
            "backup_eligible": bool(self.backup_eligible),
            "backed_up": bool(self.backed_up),
            "discoverable": self.discoverable,
            "disabled_at": self.disabled_at.isoformat() if self.disabled_at else None,
            "disabled_reason": self.disabled_reason,
        }


class WebAuthnChallenge(Base):
    """A single-use, short-lived WebAuthn challenge."""

    __tablename__ = "webauthn_challenge"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # NULL for a passwordless sign-in: the user is not known until the
    # browser answers with a credential.
    user_id = Column(
        GUID(), ForeignKey(_USER_FK, ondelete="CASCADE"), nullable=True, index=True
    )
    purpose = Column(String(20), nullable=False)
    # base64url of the random challenge bytes.
    challenge = Column(String(128), nullable=False)
    # For the second factor: the ``jti`` of the MFA-pending token it was
    # issued for, so the answer cannot be replayed under another sign-in.
    pending_jti = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=_utcnow)
    expires_at = Column(DateTime, nullable=False, index=True)
    consumed_at = Column(DateTime, nullable=True)

    def __repr__(self):
        return f"<WebAuthnChallenge(purpose={self.purpose}, user_id={self.user_id})>"


class UserPasskeyPreference(Base):
    """A user's own opt-in to passwordless sign-in."""

    __tablename__ = "user_passkey_preference"

    user_id = Column(GUID(), ForeignKey(_USER_FK, ondelete="CASCADE"), primary_key=True)
    passwordless_enabled = Column(Boolean, nullable=False, default=False)
    # Set when an administrator resets the user's sign-in factors: the
    # phishing-resistant requirement's grace period starts again from here.
    grace_from = Column(DateTime, nullable=True)
    # Argon2 hashes of the unused backup codes issued with the user's first
    # passkey, for a user with no authenticator app (whose codes live on
    # user_mfa_enrollment instead).  NULL when none were issued.
    backup_codes_hashed = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=_utcnow, onupdate=_utcnow)


__all__ = [
    "UserPasskey",
    "WebAuthnChallenge",
    "UserPasskeyPreference",
    "PURPOSE_REGISTER",
    "PURPOSE_SECOND_FACTOR",
    "PURPOSE_PASSWORDLESS",
]
