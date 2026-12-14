# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""VMM child hosts: install the OpenBSD agent package under the name it declares

The OpenBSD agent package declares ``sysmanage-agent-<v>p0`` (the port's
REVISION = 0), but the stored install commands (j8install08ppacopr, then
q58vmmopenbsd80) download the flat release asset
``sysmanage-agent-<v>-openbsd80.tgz`` to ``/tmp/sysmanage-agent.tgz``.
pkg_add refuses a file whose name is not its +CONTENTS @name ("Package name
is not consistent"), so those commands could never install the agent.

The agent's release now also publishes every OpenBSD package per release
under its declared name:
``agent/openbsd/packages/<v>/<release>/sysmanage-agent-<v>p0.tgz`` (+
``.sha256``) on repo.sysmanage.org.  This rewrites the OpenBSD 7.9 and 8.0
``vmm`` rows to fetch that file under that name, check its checksum and
install it -- the same recipe as the Pro+ engines' dispatch table
(agent_install.pxi), with the release fixed by the row instead of read from
``uname -r``.  One shell command, so it works whether the caller runs the
list as one script or each entry in its own shell.

Data only: a plain UPDATE of the two rows (no-op where they are absent), so
it is idempotent and identical on SQLite and PostgreSQL.  The downgrade puts
back q58vmmopenbsd80's commands.

Revision ID: q141obsdpkgname
Revises: q140pqdefaults
"""

import json
from typing import Sequence, Union

from sqlalchemy import text

from alembic import op

revision: str = "q141obsdpkgname"
down_revision: Union[str, None] = "q140pqdefaults"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SUPPORTED = ("7.9", "8.0")
_REPO = "https://repo.sysmanage.org/agent/openbsd"
_API_URL = "https://api.github.com/repos/bceverly/sysmanage-agent/releases/latest"
_SERVICE = ["rcctl enable sysmanage_agent", "rcctl start sysmanage_agent"]


def _commands(version: str) -> str:
    """Fetch, check and install the release's package under its own name.

    No single quotes (cloud-init renders entries as YAML single-quoted
    scalars) and no literal ``$VERSION`` (callers string-replace it)."""
    install = (
        "set -eu; cd /tmp; "
        f"V=$(ftp -Vo - {_REPO}/latest.txt); "
        "F=sysmanage-agent-${V}p0.tgz; "
        f"B={_REPO}/packages/$V/{version}; "
        "ftp -Vo $F $B/$F; ftp -Vo $F.sha256 $B/$F.sha256; "
        "read -r E _ < $F.sha256; "
        '[ "$E" = "$(sha256 -q $F)" ] || '
        "{ echo sysmanage-agent: checksum mismatch >&2; exit 1; }; "
        "pkg_add -D unsigned ./$F; rm -f $F $F.sha256"
    )
    return json.dumps([install] + _SERVICE)


def _previous_commands(version: str) -> str:
    """q58vmmopenbsd80's commands, for the downgrade."""
    package = (
        "https://github.com/bceverly/sysmanage-agent/releases/download/"
        "${LATEST}/sysmanage-agent-${VERSION}-openbsd"
        + version.replace(".", "")
        + ".tgz"
    )
    return json.dumps(
        [
            "LATEST=$(ftp -V -o - "
            + _API_URL
            + ' | grep -o \'"tag_name": *"[^"]*"\' | grep -o \'v[0-9.]*\')',
            "VERSION=${LATEST#v}",
            "ftp -V -o /tmp/sysmanage-agent.tgz " + package,
            "pkg_add -D unsigned /tmp/sysmanage-agent.tgz",
            "rm -f /tmp/sysmanage-agent.tgz",
        ]
        + _SERVICE
    )


def _write(builder) -> None:
    bind = op.get_bind()
    now = "CURRENT_TIMESTAMP" if bind.dialect.name == "sqlite" else "NOW()"
    for version in SUPPORTED:
        bind.execute(
            # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
            text(
                "UPDATE child_host_distribution SET agent_install_commands = :cmds, "
                f"updated_at = {now} WHERE child_type = 'vmm' "
                "AND distribution_name = 'OpenBSD' AND distribution_version = :version"
            ),
            {"cmds": builder(version), "version": version},
        )


def upgrade() -> None:
    _write(_commands)


def downgrade() -> None:
    _write(_previous_commands)
