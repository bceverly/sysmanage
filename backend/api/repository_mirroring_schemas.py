# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pydantic request models for the Repository Mirroring API.

Extracted from ``backend.api.repository_mirroring`` to keep that module under
the line-count cap.  Re-imported back there so the public API is unchanged.
"""

import re
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator

# ROADMAP 28.5: these fields are written into apt-mirror's config, dnf .repo
# files and repo file NAMES that root reads on the mirror host, and the key URLs
# are fetched by ``curl`` there.  A newline added config directives, a ``/`` in
# a repo id walked out of the repo directory and ``file://`` copied local files
# into the served tree.  fullmatch, never ``$`` (it accepts a trailing newline).
_UPSTREAM_SCHEMES = ("http", "https", "ftp", "rsync")
_KEY_SCHEMES = ("http", "https")
_TOKEN_PATTERNS = {
    "suite": re.compile(r"[A-Za-z0-9._/-]{1,100}"),
    "release": re.compile(r"[A-Za-z0-9._/-]{1,100}"),
    "components": re.compile(r"[A-Za-z0-9._/-]+(?: [A-Za-z0-9._/-]+)*"),
    "architectures": re.compile(r"[A-Za-z0-9_-]+(?:[, ]+[A-Za-z0-9_-]+)*"),
    "repoid": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"),
    "repo_alias": re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"),
}


def _url_with_scheme(value: Optional[str], schemes) -> Optional[str]:
    """``value`` when empty or a URL of one of ``schemes`` with a host and no
    whitespace or control character; else ValueError."""
    if not value:
        return value
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("URL may not contain spaces or control characters")
    parts = urlsplit(value)
    if parts.scheme.lower() not in schemes or not parts.hostname:
        raise ValueError("URL must start with " + ", ".join(s + "://" for s in schemes))
    return value


def _plain_token(field: str, value: Optional[str]) -> Optional[str]:
    """``value`` when empty or plain text for ``field``; else ValueError."""
    if value and not _TOKEN_PATTERNS[field].fullmatch(value):
        raise ValueError(field + " holds characters a mirror config cannot carry")
    return value


class _MirrorFieldChecks(BaseModel):
    """The 28.5 checks shared by create and update."""

    @field_validator("upstream_url", check_fields=False)
    @classmethod
    def _upstream(cls, value):
        return _url_with_scheme(value, _UPSTREAM_SCHEMES)

    @field_validator("gpgkey_url", "signing_key_url", check_fields=False)
    @classmethod
    def _key_url(cls, value):
        return _url_with_scheme(value, _KEY_SCHEMES)

    @field_validator(*_TOKEN_PATTERNS, check_fields=False)
    @classmethod
    def _token(cls, value, info):
        return _plain_token(info.field_name, value)


class SnapTrackRequest(BaseModel):
    """Track a snap for capture into a mirror (Phase 17.1).

    ``snap_name`` follows the Snapcraft naming rule (lowercase alnum + single
    hyphens); ``channel`` is a ``track/risk/branch`` spec.  The snap_proxy_engine
    re-validates both defensively at capture time.
    """

    snap_name: str = Field(
        ..., min_length=1, max_length=100, pattern=r"^[a-z0-9](?:-?[a-z0-9])*$"
    )
    channel: str = Field(
        default="latest/stable",
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9._/-]+$",
    )


class ImageTrackRequest(BaseModel):
    """Track a container image for capture into a mirror (Phase 17.2).

    ``registry`` is a host[:port]; ``repository`` is an OCI repo path
    (lowercase); ``tag`` follows the OCI tag rule.  The oci_proxy_engine
    re-validates all three defensively at capture time.
    """

    registry: str = Field(
        ..., min_length=1, max_length=255, pattern=r"^[A-Za-z0-9.\-:]+$"
    )
    repository: str = Field(
        ..., min_length=1, max_length=255, pattern=r"^[a-z0-9]+(?:[._\-/][a-z0-9]+)*$"
    )
    tag: str = Field(
        default="latest",
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$",
    )


class MirrorCreateRequest(_MirrorFieldChecks):
    name: str = Field(..., min_length=1, max_length=120)
    package_manager: str = Field(..., min_length=1, max_length=20)
    upstream_url: str = Field(..., min_length=1, max_length=500)
    host_id: str
    suite: Optional[str] = None
    components: Optional[str] = None
    architectures: Optional[str] = None
    repoid: Optional[str] = None
    gpgkey_url: Optional[str] = None
    repo_alias: Optional[str] = None
    release: Optional[str] = None
    signing_key_url: Optional[str] = None
    bandwidth_cap_kbps: int = Field(default=0, ge=0)
    sync_cron: str = Field(default="0 4 * * *")
    network_tier: Optional[str] = None
    enabled: bool = True
    known_version_id: Optional[str] = None  # Phase 10.4.4 -- set by the dropdown


class MirrorUpdateRequest(_MirrorFieldChecks):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    upstream_url: Optional[str] = Field(None, min_length=1, max_length=500)
    suite: Optional[str] = None
    components: Optional[str] = None
    architectures: Optional[str] = None
    repoid: Optional[str] = None
    gpgkey_url: Optional[str] = None
    repo_alias: Optional[str] = None
    release: Optional[str] = None
    signing_key_url: Optional[str] = None
    bandwidth_cap_kbps: Optional[int] = Field(None, ge=0)
    sync_cron: Optional[str] = None
    network_tier: Optional[str] = None
    enabled: Optional[bool] = None
    known_version_id: Optional[str] = None  # Phase 10.4.4 -- set by the dropdown


class MirrorSettingsRequest(BaseModel):
    mirror_root_path: Optional[str] = Field(None, min_length=1, max_length=500)
    integrity_check_cadence_hours: Optional[int] = Field(None, ge=1, le=168)
    retention_window_days: Optional[int] = Field(None, ge=0, le=365)
    default_bandwidth_cap_kbps: Optional[int] = Field(None, ge=0)
    snapshot_count_to_keep: Optional[int] = Field(None, ge=0, le=100)


class MirrorSetupInstallRequest(BaseModel):
    """Body for POST /setup-install/{host_id}."""

    package_manager: str = Field(
        ...,
        description="apt | dnf | zypper | pkg -- drives which install plan is emitted",
    )
