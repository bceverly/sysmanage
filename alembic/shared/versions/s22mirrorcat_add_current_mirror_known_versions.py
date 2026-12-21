# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Current releases in the mirror version catalog (28.16 G16, 2026-12-13).

The catalog stopped at Debian 12, Fedora 41, Leap 15.6, SLES 15 SP6, EL9 and
FreeBSD 14, so a host on a supported current release had no row a default
mirror could be assigned to.  Added: RHEL / Rocky / AlmaLinux / Oracle Linux
10, CentOS Stream 9 and 10, Fedora 42 and 43, Debian 13, openSUSE Leap 16.0,
FreeBSD 15.

Each pattern names its own distribution, unlike the EL9 rows' shared
``\\.el9`` (which matches every EL9 clone's kernel string, so assigning a RHEL
mirror re-pointed Rocky hosts too).  Patterns run case-insensitively over the
host's release plus the OS-family resolver's "Name version"
(``repository_mirroring._match_text``), so "Rocky 10.0" and "Rocky Linux
10.0" both match.

Upstream URLs are x86_64 / amd64, like every existing row: the catalog has no
architecture column, and the engine's dnf/pkg sync writes the URL as given.
Amazon Linux 2023 is not added: its repositories are published only through
a per-release mirror list (no stable baseurl), which the dnf sync plan cannot
use.

Idempotent (rows matched on platform + version_key); the downgrade removes
only these rows.

Revision ID: s22mirrorcat
Revises: s21cveauto
"""

import uuid
from typing import Sequence, Union

from sqlalchemy import inspect, text

from alembic import op

revision: str = "s22mirrorcat"
down_revision: Union[str, None] = "s21cveauto"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "shared_mirror_known_version"

# (platform, version_key, label, os_family, match_regex, upstream, suite,
#  repoid, repo_alias, release)
_ROWS = [
    (
        "apt",
        "debian-13",
        "Debian 13 (trixie)",
        "debian",
        r"debian(\s*gnu/linux)?\s*13\b|trixie",
        "http://deb.debian.org/debian",
        "trixie",
        None,
        None,
        None,
    ),
    (
        "dnf",
        "rhel10-baseos",
        "RHEL 10 -- BaseOS",
        "rhel",
        r"red\s*hat(\s*enterprise)?(\s*linux)?\s*10\b|rhel\s*10\b",
        "https://cdn.redhat.com/content/dist/rhel10/10/x86_64/baseos/os/",
        None,
        "rhel-10-for-x86_64-baseos-rpms",
        None,
        None,
    ),
    (
        "dnf",
        "rocky10-baseos",
        "Rocky Linux 10 -- BaseOS",
        "rocky",
        r"rocky(\s*linux)?\s*10\b",
        "https://dl.rockylinux.org/pub/rocky/10/BaseOS/x86_64/os/",
        None,
        "rocky-10-baseos",
        None,
        None,
    ),
    (
        "dnf",
        "alma10-baseos",
        "AlmaLinux 10 -- BaseOS",
        "alma",
        r"almalinux\s*10\b",
        "https://repo.almalinux.org/almalinux/10/BaseOS/x86_64/os/",
        None,
        "alma-10-baseos",
        None,
        None,
    ),
    (
        "dnf",
        "ol10-baseos",
        "Oracle Linux 10 -- BaseOS",
        "oracle",
        r"oracle\s*linux(\s*server)?\s*10\b",
        "https://yum.oracle.com/repo/OracleLinux/OL10/baseos/latest/x86_64",
        None,
        "ol10_baseos_latest",
        None,
        None,
    ),
    (
        "dnf",
        "centos-stream-9-baseos",
        "CentOS Stream 9 -- BaseOS",
        "centos-stream",
        r"centos\s*stream\s*9\b",
        "https://mirror.stream.centos.org/9-stream/BaseOS/x86_64/os/",
        None,
        "centos-stream-9-baseos",
        None,
        None,
    ),
    (
        "dnf",
        "centos-stream-10-baseos",
        "CentOS Stream 10 -- BaseOS",
        "centos-stream",
        r"centos\s*stream\s*10\b",
        "https://mirror.stream.centos.org/10-stream/BaseOS/x86_64/os/",
        None,
        "centos-stream-10-baseos",
        None,
        None,
    ),
    (
        "dnf",
        "fedora-42",
        "Fedora 42 -- Everything",
        "fedora",
        r"\.fc42\b|fedora(\s*linux)?\s*42\b",
        "https://dl.fedoraproject.org/pub/fedora/linux/releases/42/Everything/x86_64/os/",
        None,
        "fedora-42-everything",
        None,
        None,
    ),
    (
        "dnf",
        "fedora-43",
        "Fedora 43 -- Everything",
        "fedora",
        r"\.fc43\b|fedora(\s*linux)?\s*43\b",
        "https://dl.fedoraproject.org/pub/fedora/linux/releases/43/Everything/x86_64/os/",
        None,
        "fedora-43-everything",
        None,
        None,
    ),
    (
        "zypper",
        "leap-16.0",
        "openSUSE Leap 16.0 -- OSS",
        "opensuse-leap",
        r"(opensuse|leap).*\b16\.0\b",
        "http://download.opensuse.org/distribution/leap/16.0/repo/oss/",
        None,
        None,
        "leap-16-0-oss",
        None,
    ),
    (
        "pkg",
        "freebsd-15",
        "FreeBSD 15 -- quarterly (amd64)",
        "freebsd",
        r"freebsd\s*15\b",
        "https://pkg.FreeBSD.org/FreeBSD:15:amd64/quarterly",
        None,
        None,
        None,
        "FreeBSD:15:amd64",
    ),
]

_INSERT = (
    f"INSERT INTO {_TABLE} (id, platform, version_key, label, os_family, "
    "match_regex, default_upstream_url, default_suite, default_repoid, "
    "default_repo_alias, default_release, is_active) VALUES (:id, :platform, "
    ":version_key, :label, :os_family, :match_regex, :upstream, :suite, "
    ":repoid, :alias, :release, :active)"
)


def _exists(bind, platform: str, version_key: str) -> bool:
    return bool(
        list(
            bind.execute(
                # _TABLE is this migration's own constant; every value is a bound parameter.
                # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
                text(
                    f"SELECT id FROM {_TABLE} "
                    "WHERE platform = :platform AND version_key = :version_key"
                ),
                {"platform": platform, "version_key": version_key},
            )
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table(_TABLE):
        return
    for row in _ROWS:
        platform, version_key, label, family, regex = row[:5]
        upstream, suite, repoid, alias, release = row[5:]
        if _exists(bind, platform, version_key):
            continue
        bind.execute(
            # _TABLE is this migration's own constant; every value is a bound parameter.
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            text(_INSERT),
            {
                "id": str(uuid.uuid4()),
                "platform": platform,
                "version_key": version_key,
                "label": label,
                "os_family": family,
                "match_regex": regex,
                "upstream": upstream,
                "suite": suite,
                "repoid": repoid,
                "alias": alias,
                "release": release,
                "active": True,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table(_TABLE):
        return
    for row in _ROWS:
        bind.execute(
            # _TABLE is this migration's own constant; every value is a bound parameter.
            # nosemgrep: python.sqlalchemy.security.audit.avoid-sqlalchemy-text.avoid-sqlalchemy-text
            text(
                f"DELETE FROM {_TABLE} "
                "WHERE platform = :platform AND version_key = :version_key"
            ),
            {"platform": row[0], "version_key": row[1]},
        )
