# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Debian child hosts install the agent from the SysManage Debian repository

The Debian rows of ``child_host_distribution`` (kvm 11 and 12, lxd 12, vmm 12,
wsl 12, and the Debian-based wsl Kali row) install the agent with
``add-apt-repository -y ppa:bceverly/sysmanage-agent`` (j8install08ppacopr,
f6g7h8i9j0k1).  The Launchpad PPA publishes Ubuntu series only, so on Debian
``add-apt-repository`` fails and the agent never installs.  Community uses
these rows for child hosts and for the first-boot snippets (ROADMAP 28.27),
so both failed on Debian.

This rewrites those rows to the SysManage Debian APT repository on
repo.sysmanage.org (signed-by keyring, ``stable main``) -- the same recipe as
the Pro+ engines' dispatch table (provisioning_engine ``agent_install.pxi``,
``"debian"``) and the docs' Downloads page.  The only difference from the
engine's copy is quoting: the ``echo`` uses double quotes so no entry carries
a single quote, whatever shell or YAML wrapper a caller puts round it.

Only rows still on the PPA are touched, so a row an admin edited (a private
mirror, say) is left alone; a re-run finds nothing to change.  Data only:
plain UPDATEs, identical on SQLite and PostgreSQL.  The downgrade puts the
PPA commands back on the rows that carry exactly this migration's commands.

Fresh installs build ``child_host_distribution`` only through this chain (no
other seed exists), so they end up with these commands too.

Revision ID: q144debianapt
Revises: q143goneagent
"""

import json
from typing import Sequence, Union

from sqlalchemy import text

from alembic import op

revision: str = "q144debianapt"
down_revision: Union[str, None] = "q143goneagent"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REPO = "https://repo.sysmanage.org/agent"
_KEYRING = "/usr/share/keyrings/sysmanage-archive-keyring.gpg"
_PPA = "ppa:bceverly/sysmanage-agent"

# Debian and the Debian-based WSL Kali distribution.
DEBIAN_NAMES = ("Debian", "Kali")

# The engine table's "debian" recipe (agent_install.pxi), double-quoted echo.
DEBIAN_COMMANDS = [
    "apt-get update",
    # https needs a CA bundle, which a minimal Debian may lack; curl and
    # gnupg fetch and install the keyring.
    "apt-get install -y ca-certificates curl gnupg",
    "install -d -m 0755 /usr/share/keyrings",
    f"curl -fsSL {_REPO}/sysmanage-archive-keyring.gpg -o {_KEYRING}",
    f"chmod 0644 {_KEYRING}",
    f'echo "deb [signed-by={_KEYRING}] {_REPO}/deb stable main"'
    " > /etc/apt/sources.list.d/sysmanage-agent.list",
    "apt-get update",
    "apt-get install -y sysmanage-agent",
]
DEBIAN_METHOD = "apt_sysmanage"

# What j8install08ppacopr wrote on the kvm / lxd / vmm rows (its hand-made
# JSON layout) and f6g7h8i9j0k1 on the wsl rows, for the downgrade.
_PPA_STEP = f"add-apt-repository -y {_PPA}"
_PREVIOUS_MACHINE = (
    '[\n        "'
    + '",\n        "'.join(
        [_PPA_STEP, "apt-get update", "apt-get install -y sysmanage-agent"]
    )
    + '"\n    ]'
)
_PREVIOUS_WSL = json.dumps(
    [
        "apt-get update",
        "apt-get install -y software-properties-common",
        _PPA_STEP,
        "apt-get update",
        "apt-get install -y sysmanage-agent",
    ]
)


def _now() -> str:
    return "CURRENT_TIMESTAMP" if op.get_bind().dialect.name == "sqlite" else "NOW()"


def upgrade() -> None:
    bind = op.get_bind()
    for name in DEBIAN_NAMES:
        bind.execute(
            # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
            text(
                "UPDATE child_host_distribution SET agent_install_commands = :cmds, "
                f"agent_install_method = :method, updated_at = {_now()} "
                "WHERE distribution_name = :name "
                "AND agent_install_commands LIKE :ppa"
            ),
            {
                "cmds": json.dumps(DEBIAN_COMMANDS),
                "method": DEBIAN_METHOD,
                "name": name,
                "ppa": f"%{_PPA}%",
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    for name in DEBIAN_NAMES:
        for wsl, previous, method in (
            (True, _PREVIOUS_WSL, "apt_launchpad"),
            (False, _PREVIOUS_MACHINE, "apt_obs"),
        ):
            bind.execute(
                # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
                text(
                    "UPDATE child_host_distribution SET "
                    "agent_install_commands = :cmds, agent_install_method = :method, "
                    f"updated_at = {_now()} WHERE distribution_name = :name "
                    "AND agent_install_commands = :ours AND "
                    + ("child_type = 'wsl'" if wsl else "child_type <> 'wsl'")
                ),
                {
                    "cmds": previous,
                    "method": method,
                    "name": name,
                    "ours": json.dumps(DEBIAN_COMMANDS),
                },
            )
