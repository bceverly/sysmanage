# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pydantic models for secrets API.
"""

from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

from backend.i18n import _


def plain_filename_problem(value: Optional[str]) -> bool:
    """Whether a secret's file name is anything but a plain file name.

    The name is joined onto a directory on the host when the secret is
    deployed (the certificate store, the SSH directory), so a separator or a
    ``..`` would walk out of that directory. Control characters (NUL and a
    trailing newline included) and a leading ``-`` are refused too: the name
    can end up on a command line or in a log line. ``None`` and ``""`` mean
    "no file name" and stay allowed.
    """
    if not value:
        return False
    if value in (".", "..") or ".." in value or value.startswith("-"):
        return True
    if "/" in value or "\\" in value:
        return True
    return any(ord(char) < 32 or ord(char) == 127 for char in value)


def _check_filename(value: Optional[str]) -> Optional[str]:
    if plain_filename_problem(value):
        raise ValueError(
            _(
                "The file name must be a plain file name: no path separators, "
                "no '..', no control characters and no leading '-'"
            )
        )
    return value


class SecretCreate(BaseModel):
    """Model for creating a new secret."""

    name: str = Field(
        ..., min_length=1, max_length=255, description="Name of the secret"
    )
    filename: Optional[str] = Field(
        None,
        max_length=255,
        description="Filename for the secret (e.g., id_rsa.pub, server.crt)",
    )

    @field_validator("filename")
    @classmethod
    def _plain_filename(cls, value: Optional[str]) -> Optional[str]:
        return _check_filename(value)

    secret_type: str = Field(..., description="Type of secret (e.g., 'ssh_key')")
    content: str = Field(..., min_length=1, description="The secret content")
    secret_subtype: Optional[str] = Field(
        None,
        description="For SSH keys: 'public', 'private', 'ca' | For SSL certificates: 'root', 'intermediate', 'chain', 'key_file', 'certificate' | For Database credentials: 'postgresql', 'mysql', 'oracle', 'sqlserver', 'sqlite' | For API keys: 'github', 'salesforce'",
    )


class SecretUpdate(BaseModel):
    """Model for updating an existing secret."""

    name: Optional[str] = Field(
        None, min_length=1, max_length=255, description="Name of the secret"
    )
    filename: Optional[str] = Field(
        None,
        max_length=255,
        description="Filename for the secret (e.g., id_rsa.pub, server.crt)",
    )

    @field_validator("filename")
    @classmethod
    def _plain_filename(cls, value: Optional[str]) -> Optional[str]:
        return _check_filename(value)

    content: Optional[str] = Field(None, min_length=1, description="The secret content")
    secret_subtype: Optional[str] = Field(
        None,
        description="For SSH keys: 'public', 'private', 'ca' | For SSL certificates: 'root', 'intermediate', 'chain', 'key_file', 'certificate' | For Database credentials: 'postgresql', 'mysql', 'oracle', 'sqlserver', 'sqlite' | For API keys: 'github', 'salesforce'",
    )


class SecretResponse(BaseModel):
    """Model for secret responses (without content)."""

    id: str
    name: str
    filename: Optional[str] = None
    secret_type: str
    secret_subtype: Optional[str] = None
    created_at: str
    updated_at: str
    created_by: str
    updated_by: str


class SecretWithContent(SecretResponse):
    """Model for secret responses with content (for viewing)."""

    content: str


class SSHKeyDeployRequest(BaseModel):
    """Model for SSH key deployment request."""

    host_id: str = Field(..., description="Target host ID")
    username: str = Field(..., description="Target username")
    secret_ids: List[str] = Field(
        ..., min_items=1, description="List of secret IDs to deploy"
    )


class CertificateDeployRequest(BaseModel):
    """Model for certificate deployment request."""

    host_id: str = Field(..., description="Target host ID")
    secret_ids: List[str] = Field(
        ..., min_items=1, description="List of certificate secret IDs to deploy"
    )
