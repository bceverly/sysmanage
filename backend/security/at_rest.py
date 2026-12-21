# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secrets the server must read back in the clear, kept encrypted in the
database (ROADMAP 28.5).

A credential the server SENDS somewhere (the Ubuntu Pro contract key, the NVD
API key, a federation peer's bearer token) cannot be hashed; it is encrypted
with Fernet under a key derived from the server's own configuration, so a
copy of the database alone (a dump, a backup, a replica) does not give it
away.  Values carry a ``enc1:`` prefix; a value without one is a row written
before this release and is read as it is until the migration (or the next
write) encrypts it.

Key: ``security.at_rest_encryption_key`` when set, else derived from
``security.jwt_secret`` through HKDF-SHA256 with its own label, so it never
equals the MFA key or the token-signing key.
"""

import base64
import json
import logging
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.types import JSON, String, Text, TypeDecorator

from backend.config import config

logger = logging.getLogger(__name__)

PREFIX = "enc1:"
_HKDF_INFO = b"sysmanage-at-rest-encryption-v1"
_HKDF_SALT = b"sysmanage-at-rest-key-salt"


def _derive(material: str) -> bytes:
    return base64.urlsafe_b64encode(
        HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_HKDF_SALT,
            info=_HKDF_INFO,
        ).derive(material.encode())
    )


def _fernet(security: Optional[dict] = None) -> Fernet:
    cfg = security if security is not None else config.get_config().get("security", {})
    material = cfg.get("at_rest_encryption_key") or cfg.get("jwt_secret")
    if not material:
        raise RuntimeError(
            "Encrypting secrets at rest needs security.jwt_secret (or "
            "security.at_rest_encryption_key) in the server's configuration"
        )
    return Fernet(_derive(material))


def is_encrypted(value: Optional[str]) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt(value: Optional[str], security: Optional[dict] = None) -> Optional[str]:
    """Encrypt ``value`` (None and already-encrypted values pass through)."""
    if value is None or is_encrypted(value):
        return value
    return PREFIX + _fernet(security).encrypt(value.encode()).decode()


def decrypt(value: Optional[str], security: Optional[dict] = None) -> Optional[str]:
    """The clear value of a stored one.  A value without the prefix is an old
    clear row and is returned as it is; one that no longer decrypts (the key
    changed) reads as absent, and says so in the log without the value."""
    if not is_encrypted(value):
        return value
    try:
        return _fernet(security).decrypt(value[len(PREFIX) :].encode()).decode()
    except InvalidToken:
        logger.warning(
            "A secret stored encrypted no longer decrypts (was the server's "
            "jwt_secret or at_rest_encryption_key changed?); treating it as unset"
        )
        return None


class _Encrypted(TypeDecorator):  # pylint: disable=too-many-ancestors
    """A column whose value is encrypted on the way in and decrypted on the
    way out.  Never filter on it by value: the stored text differs each time."""

    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt(value)

    def process_result_value(self, value, dialect):
        return decrypt(value)

    def process_literal_param(self, value, dialect):
        # A secret is never rendered into SQL text.
        raise ValueError("an encrypted column takes bound values only")

    @property
    def python_type(self):
        return str


class EncryptedString(_Encrypted):  # pylint: disable=too-many-ancestors
    impl = String


class EncryptedText(_Encrypted):  # pylint: disable=too-many-ancestors
    impl = Text


# The one key of an encrypted JSON column's stored value.
JSON_KEY = "enc1"


def encrypt_json(value: Any, security: Optional[dict] = None) -> Any:
    """``{"enc1": <encrypted JSON text>}`` for a JSON value (None stays None;
    an already-encrypted value passes through)."""
    if value is None or is_encrypted_json(value):
        return value
    return {JSON_KEY: encrypt(json.dumps(value, sort_keys=True), security)}


def is_encrypted_json(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {JSON_KEY}
        and is_encrypted(value[JSON_KEY])
    )


def decrypt_json(value: Any, security: Optional[dict] = None) -> Any:
    """The clear JSON value of a stored one; an old clear value is returned
    as it is, one that no longer decrypts reads as an empty mapping."""
    if not is_encrypted_json(value):
        return value
    text = decrypt(value[JSON_KEY], security)
    return json.loads(text) if text is not None else {}


class EncryptedJSON(TypeDecorator):  # pylint: disable=too-many-ancestors
    """A JSON column (a notification channel's configuration: webhook URLs
    and headers that carry tokens) stored as one encrypted value.  Still a
    JSON column in the database, so no schema change; never query inside it."""

    impl = JSON
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return encrypt_json(value)

    def process_result_value(self, value, dialect):
        return decrypt_json(value)

    def process_literal_param(self, value, dialect):
        raise ValueError("an encrypted column takes bound values only")

    @property
    def python_type(self):
        return dict
