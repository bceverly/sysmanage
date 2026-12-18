#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every route that sends an agent a command checks a role, or says why not.

ROADMAP 28.5: authorization on every endpoint that reaches a host, generated
from the code so a new endpoint without a check fails CI.  The command
inventory's sender scan (scripts/command_inventory_senders.py) finds every
route that queues a command and whether it checks a role.  This compares the
routes WITHOUT one against security/login-only-routes.yaml, where each such
route is listed with the reason a login is enough.

It fails, with numbered steps, when:
  * a command-sending route checks no role and is not listed (a new
    endpoint, or a check that was removed);
  * a listed route now checks a role, or no longer sends a command (the entry
    is stale: delete it);
  * an entry has no reason.

Only the server's own source is needed: the command names come from
security/command-inventory.yaml.  Pro+ engine routes are judged only when
--proplus-repo points at a checkout (entries under
"sysmanage-professional-plus/" are skipped otherwise).

    check_login_only_routes.py [--proplus-repo DIR]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# pylint: disable=wrong-import-position
from command_inventory_scan import Index, build_index  # noqa: E402
from command_inventory_senders import scan_senders  # noqa: E402

# pylint: enable=wrong-import-position

REPO = HERE.parent
INVENTORY = REPO / "security" / "command-inventory.yaml"
LISTED = REPO / "security" / "login-only-routes.yaml"
PROPLUS = "sysmanage-professional-plus/"


def unguarded_routes(server: Path, proplus, inventory: Path = INVENTORY) -> dict:
    """{(route, where): {command, ...}} for every command-sending route that
    checks no role."""
    data = yaml.safe_load(inventory.read_text(encoding="utf-8")) or {}
    index = build_index(server, ["backend"], "sysmanage", Index())
    if proplus is not None:
        build_index(proplus, ["module-source"], "sysmanage-professional-plus", index)
    senders = scan_senders(
        index, set(data.get("commands") or {}), set(data.get("message_types") or {})
    )
    found: dict = {}
    every = list(senders.sites.items()) + [(s.name, [s]) for s in senders.dynamic]
    for name, sites in every:
        for site in sites:
            for context in site.contexts:
                if context.is_route and not context.roles and not context.guards:
                    found.setdefault((context.label, context.where), set()).add(name)
    return found


def listed_routes(path: Path) -> list:
    """The reviewed entries: dicts with route, where and reason."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [e for e in data.get("routes") or [] if isinstance(e, dict)]


def problems(found: dict, listed: list, with_proplus: bool) -> list:
    """What is wrong, one line each."""
    out = []
    keys = set()
    for entry in listed:
        key = (str(entry.get("route", "")), str(entry.get("where", "")))
        keys.add(key)
        if not str(entry.get("reason") or "").strip():
            out.append(f"no reason given for {key[0]} ({key[1]})")
        if key not in found and (with_proplus or not key[1].startswith(PROPLUS)):
            out.append(
                f"listed but no longer a command-sending route without a role "
                f"check: {key[0]} ({key[1]})"
            )
    for (route, where), commands in sorted(found.items()):
        if (route, where) not in keys:
            out.append(
                f"no role check and not listed: {route} ({where}) "
                f"sends {', '.join(sorted(commands))}"
            )
    return out


def explain(found_problems: list) -> str:
    """The failure message, with what to do."""
    lines = ["[FAIL] command-sending routes without a role check:"]
    lines += [f"  - {p}" for p in found_problems]
    lines += [
        "",
        "How to fix:",
        "  1. A route that sends an agent a command should check the role that",
        "     action needs: current_user.has_role(SecurityRoles.<ROLE>) with a",
        "     fixed, translated 403 (see backend/api/fleet.py).",
        "  2. Only if what it makes the agent do cannot change the host (a",
        "     resend of a report, with fixed parameters), list it in",
        f"     {LISTED.relative_to(REPO)} with the reason a login is enough.",
        "  3. Delete an entry the check calls stale: the route now checks a role",
        "     or no longer sends a command.",
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    """Check; 0 when every unchecked route is listed with a reason."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--proplus-repo", default=None)
    args = parser.parse_args(argv)
    proplus = Path(args.proplus_repo) if args.proplus_repo else None
    if proplus is not None and not (proplus / "module-source").is_dir():
        proplus = None
    found = unguarded_routes(REPO, proplus)
    if proplus is None:
        found = {k: v for k, v in found.items() if not k[1].startswith(PROPLUS)}
    issues = problems(found, listed_routes(LISTED), proplus is not None)
    if issues:
        print(explain(issues))
        return 1
    scope = "server and Pro+ engines" if proplus else "server (Pro+ not scanned)"
    print(
        f"[OK] every command-sending route checks a role or is listed with a "
        f"reason ({len(found)} listed; {scope})."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
