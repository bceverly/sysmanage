#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Every way to make an agent act, in one table (ROADMAP 28.1).

Joins what the code says (``command_inventory_scan.py``: what the agent
accepts and the handler each reaches; ``command_inventory_senders.py``: who
sends each one, from which route or background job, checking which roles)
with what only a reader can say (``security/command-inventory.yaml``: what
it can do on the host, what it runs as, what validates its input, whether it
is a deliberate remote-code-execution feature, and review notes), and writes
``docs/security/command-inventory.md``.

    command_inventory.py [--agent-repo DIR] [--proplus-repo DIR] [--check]

``--check`` writes nothing and fails, with numbered fix steps, when the YAML
misses a command or message type the agent accepts, lists one it no longer
accepts, has an entry without its fields, or when the generated page is
stale.  Without the agent repository there is nothing to inventory: it says
so and exits 0.  The Pro+ engines are scanned only with ``--proplus-repo``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable=wrong-import-position
from command_inventory_scan import (  # noqa: E402
    Index,
    build_index,
    command_table,
    message_table,
)
from command_inventory_senders import scan_senders  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
YAML_PATH = Path("security/command-inventory.yaml")
DOC_PATH = Path("docs/security/command-inventory.md")
SCRIPT = "scripts/command_inventory.py"
FIELDS = ("can_do", "runs_as", "validates", "deliberate_rce", "review_notes")
NOTE_FIELDS = ("severity", "where", "note")
SEVERITIES = ("high", "medium", "low")
SECTIONS = ("commands", "message_types")
# Names built with ``command_type`` that are not commands to an agent (a
# federation command to a site, say): ``name -> why``, kept in the YAML.
NOT_AGENT = "not_agent_commands"


# -- what the code says -------------------------------------------------------------


class Inventory:  # pylint: disable=too-few-public-methods
    """The derived half: accepted commands and message types, and senders."""

    def __init__(self, agent_repo: Path, server_repo: Path, proplus_repo):
        agent = build_index(agent_repo, ["src", "main.py"], "sysmanage-agent")
        self.commands = command_table(agent)
        self.messages = message_table(agent)
        index = build_index(server_repo, ["backend"], "sysmanage", Index())
        self.scanned = ["sysmanage", "sysmanage-agent"]
        if proplus_repo is not None:
            build_index(
                proplus_repo, ["module-source"], "sysmanage-professional-plus", index
            )
            self.scanned.append("sysmanage-professional-plus")
        self.senders = scan_senders(index, set(self.commands), set(self.messages))

    def sent_not_accepted(self, excluded=()) -> list:
        """Command names built somewhere that the agent has no handler for."""
        return sorted(set(self.senders.sites) - set(self.commands) - set(excluded))

    def accepted_not_sent(self) -> list:
        """Commands the agent handles that nothing builds by name."""
        return sorted(set(self.commands) - set(self.senders.sites))


# -- what only a reader can say -----------------------------------------------------


def load_yaml(path: Path) -> dict:
    """The hand-kept file, or an empty one when it does not exist yet."""
    if not path.is_file():
        return {section: {} for section in SECTIONS + (NOT_AGENT,)}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {section: data.get(section) or {} for section in SECTIONS + (NOT_AGENT,)}


def entry_problems(section: str, name: str, entry) -> list:
    """What is missing or malformed in one YAML entry."""
    if not isinstance(entry, dict):
        return [f"{section}.{name} is not a mapping"]
    problems = [
        f"{section}.{name} has no '{key}'" for key in FIELDS if key not in entry
    ]
    if "deliberate_rce" in entry and not isinstance(entry["deliberate_rce"], bool):
        problems.append(f"{section}.{name}.deliberate_rce is not true or false")
    notes = entry.get("review_notes", [])
    if not isinstance(notes, list):
        return problems + [f"{section}.{name}.review_notes is not a list"]
    for number, note in enumerate(notes, 1):
        problems.extend(
            _note_problems(f"{section}.{name}.review_notes[{number}]", note)
        )
    return problems


def _note_problems(label: str, note) -> list:
    if not isinstance(note, dict):
        return [f"{label} is not a mapping"]
    problems = [f"{label} has no '{key}'" for key in NOTE_FIELDS if not note.get(key)]
    if note.get("severity") and note["severity"] not in SEVERITIES:
        problems.append(f"{label}.severity is not one of {', '.join(SEVERITIES)}")
    return problems


# -- the page -------------------------------------------------------------------------


def cell(text) -> str:
    """Text made safe for one Markdown table cell."""
    text = "" if text is None else str(text)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def validates_text(value) -> str:
    """The ``validates`` field as one line."""
    if isinstance(value, list):
        return "<br>".join(f"`{cell(item)}`" for item in value) or "nothing"
    return cell(value)


def sender_lines(sites) -> str:
    """Each sender and what reaches it, one per line."""
    lines = []
    for site in sorted(sites, key=lambda s: (s.where, s.kind)):
        wrapped = ", inside generic_command" if site.wrapped else ""
        reached = "; ".join(context.describe() for context in site.contexts)
        lines.append(
            f"`{cell(site.where)}` ({cell(site.kind)}{wrapped}): {cell(reached)}"
        )
    return "<br>".join(lines) or "none found"


def handler_text(accepted) -> str:
    """The handler, with the delegators passed on the way."""
    if not accepted.chain:
        return f"unresolved: `{cell(accepted.expression)}`"
    hops = [f"`{cell(hop.label)}`" for hop in accepted.chain]
    return " -> ".join(hops)


def _entry_cells(entry: dict) -> list:
    return [
        cell(entry.get("can_do", "MISSING")),
        cell(entry.get("runs_as", "MISSING")),
        validates_text(entry.get("validates", "MISSING")),
        "yes" if entry.get("deliberate_rce") else "no",
    ]


def render(inventory: Inventory, data: dict) -> str:
    """The whole page."""
    parts = [_header(inventory, data), _command_table(inventory, data)]
    parts.append(_message_table(inventory, data))
    parts.append(_dynamic_table(inventory))
    parts.append(_findings(inventory, data))
    return "\n".join(parts).rstrip() + "\n"


def _header(inventory: Inventory, data: dict) -> str:
    scanned = ", ".join(inventory.scanned)
    return f"""# Command inventory: every way to make an agent act

<!-- Generated by {SCRIPT} from the code and security/command-inventory.yaml.
     Do not edit by hand: edit the YAML or the code, then run make command-inventory. -->
<!-- scanned: {scanned} -->

The route a command takes: a server endpoint or background job builds it and
queues it (`QueueOperations.enqueue_message`, where it is signed); the
outbound processor sends it over the agent's WebSocket (or the polling
transport); the agent's `MessageHandler._dispatch_received_message` checks
its signature (`command_guard.screen`) and queues it; `MessageProcessor`
dispatches it by `command_type` to a handler, which may run programs, through
`sudo -n` or the root helper `sysmanage-agent-helper` where the agent is not
root.

Derived from the code: the command and message lists, the handler each
reaches (following thin delegators), the express lane, which message types
are signed, every sender with its route (path as written in its router, before
the `/api` and `/api/v1` mount prefixes) or background caller, and the roles
checked there.  Callers of a helper are matched by name, up to four calls
away.  From `security/command-inventory.yaml`, kept by hand: what it can do,
what it runs as, what validates its input, whether it is a deliberate
remote-code-execution feature, and review notes.

Repositories scanned: {scanned}.

- Commands accepted: {len(inventory.commands)}
- Commands sent (by name): {len(inventory.senders.sites)}
- Accepted but never sent by name: {len(inventory.accepted_not_sent())}
- Sent but not accepted: {len(inventory.sent_not_accepted(data[NOT_AGENT]))}
"""


def _command_table(inventory: Inventory, data: dict) -> str:
    rows = [
        "## Commands\n",
        (
            "| Command | Agent handler | Senders (reached from [roles checked]) "
            "| Can do | Runs as | Validates input | Deliberate RCE |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for name in sorted(inventory.commands):
        accepted = inventory.commands[name]
        label = f"`{name}`" + (" (express lane)" if accepted.express else "")
        entry = data["commands"].get(name) or {}
        sites = inventory.senders.sites.get(name, [])
        cells = [
            label,
            handler_text(accepted),
            sender_lines(sites),
            *_entry_cells(entry),
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows) + "\n"


def _message_table(inventory: Inventory, data: dict) -> str:
    rows = [
        "## Inbound message types\n",
        "`command` is the envelope of every command above; its senders are theirs.\n",
        (
            "| Message type | Signed | Agent handler | Branches on | Senders "
            "| Can do | Runs as | Validates input | Deliberate RCE |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name in sorted(inventory.messages):
        accepted = inventory.messages[name]
        entry = data["message_types"].get(name) or {}
        sites = inventory.senders.message_sites.get(name, [])
        senders = "see Commands" if name == "command" else sender_lines(sites)
        cells = [
            f"`{name}`",
            "yes" if accepted.signed else "no",
            handler_text(accepted),
            ", ".join(f"`{value}`" for value in accepted.subtypes) or "-",
            senders,
            *_entry_cells(entry),
        ]
        rows.append("| " + " | ".join(cells) + " |")
    return "\n".join(rows) + "\n"


def _dynamic_table(inventory: Inventory) -> str:
    rows = [
        "## Senders whose command is chosen at run time\n",
        (
            "A command built from a value, not a name.  `any CommandType` means the "
            "value is typed as the server's `CommandType` enum (for a route, taken "
            "from the request), so every member can be sent this way.\n"
        ),
        "| Sender | Command | Expression | Reached from [roles checked] |",
        "|---|---|---|---|",
    ]
    for site in sorted(
        inventory.senders.dynamic, key=lambda s: (s.where, s.expression)
    ):
        reached = "<br>".join(cell(context.describe()) for context in site.contexts)
        rows.append(
            f"| `{cell(site.where)}` | {site.name} | `{cell(site.expression)}` | {reached} |"
        )
    if len(rows) == 5:
        rows.append("| none found | | | |")
    return "\n".join(rows) + "\n"


def _findings(inventory: Inventory, data: dict) -> str:
    parts = ["## Findings\n"]
    excluded = data[NOT_AGENT]
    parts.append(
        _list_section(
            "Sent but not accepted",
            "Built by the server or an engine, but the agent has no handler: it "
            'answers "Unknown command type".',
            [
                f"`{name}`: {sender_lines(inventory.senders.sites[name])}"
                for name in inventory.sent_not_accepted(excluded)
            ],
        )
    )
    parts.append(
        _list_section(
            "Built with command_type but not for an agent",
            "Listed under not_agent_commands in the YAML, with the reason.",
            [f"`{name}`: {cell(why)}" for name, why in sorted(excluded.items())],
        )
    )
    any_type = any(site.name == "any CommandType" for site in inventory.senders.dynamic)
    note = (
        "  The senders that take any `CommandType` (above) can still send the "
        "ones that are `CommandType` members."
        if any_type
        else ""
    )
    parts.append(
        _list_section(
            "Accepted but never sent by name",
            "The agent handles these, but nothing builds them by name: dead code on "
            "the agent, or a sender this scan cannot see." + note,
            [f"`{name}`" for name in inventory.accepted_not_sent()],
        )
    )
    parts.append(
        _list_section(
            "Senders whose route checks no role",
            "Routes that reach a sender with no `SecurityRoles` check and no guard "
            "function found.",
            _no_role_lines(inventory),
        )
    )
    parts.append(
        _list_section(
            "Deliberate remote code execution",
            "Each needs its controls listed: off unless the host's own config turns "
            "it on, approval where it exists, audit on both sides.",
            [
                f"`{name}`: {cell(entry.get('can_do'))}"
                for section in SECTIONS
                for name, entry in sorted(data[section].items())
                if isinstance(entry, dict) and entry.get("deliberate_rce")
            ],
        )
    )
    parts.append(_concerns(data))
    return "\n".join(parts)


def _list_section(title: str, intro: str, lines: list) -> str:
    body = "\n".join(f"- {line}" for line in lines) if lines else "- none found"
    return f"### {title}\n\n{intro}\n\n{body}\n"


def _no_role_lines(inventory: Inventory) -> list:
    found = {}
    every = list(inventory.senders.sites.items()) + [
        (site.name, [site]) for site in inventory.senders.dynamic
    ]
    for name, sites in every:
        for site in sites:
            for context in site.contexts:
                if context.is_route and not context.roles and not context.guards:
                    found.setdefault((context.label, context.where), set()).add(name)
    return [
        f"{cell(label)} (`{cell(where)}`): {', '.join(f'`{n}`' for n in sorted(names))}"
        for (label, where), names in sorted(found.items())
    ]


def _notes_of(entry) -> list:
    """An entry's well-formed review notes."""
    notes = entry.get("review_notes") if isinstance(entry, dict) else None
    return [note for note in notes or [] if isinstance(note, dict)]


def _concerns(data: dict) -> str:
    rows = [
        "### Review concerns, most severe first (the 28.2 worklist)\n",
        "| Severity | Command | Where | Concern |",
        "|---|---|---|---|",
    ]
    concerns = [
        (name, note)
        for section in SECTIONS
        for name, entry in data[section].items()
        for note in _notes_of(entry)
    ]
    order = {severity: rank for rank, severity in enumerate(SEVERITIES)}
    concerns.sort(key=lambda item: (order.get(item[1].get("severity"), 9), item[0]))
    for name, note in concerns:
        rows.append(
            f"| {cell(note.get('severity'))} | `{name}` | `{cell(note.get('where'))}` "
            f"| {cell(note.get('note'))} |"
        )
    if len(rows) == 3:
        rows.append("| | | | none recorded |")
    return "\n".join(rows) + "\n"


# -- the check ------------------------------------------------------------------------


def yaml_problems(inventory: Inventory, data: dict) -> list:
    """Every way the hand-kept YAML disagrees with the code."""
    problems = []
    for section, accepted in (
        ("commands", inventory.commands),
        ("message_types", inventory.messages),
    ):
        listed = data[section]
        for name in sorted(set(accepted) - set(listed)):
            problems.append(("missing", section, name))
        for name in sorted(set(listed) - set(accepted)):
            problems.append(("gone", section, name))
        for name in sorted(set(listed) & set(accepted)):
            for problem in entry_problems(section, name, listed[name]):
                problems.append(("malformed", section, problem))
    for name in sorted(set(data[NOT_AGENT]) - set(inventory.senders.sites)):
        problems.append(("unsent", NOT_AGENT, name))
    for name in sorted(set(data[NOT_AGENT]) & set(inventory.commands)):
        problems.append(("accepted", NOT_AGENT, name))
    return problems


def explain_yaml(problems: list, yaml_path: Path) -> str:
    """The failure message for the YAML, with numbered fix steps."""
    lines = [f"[FAIL] {yaml_path} does not match what the agent accepts."]
    for kind, section, name in problems:
        what = {
            "missing": f"the agent accepts {section[:-1].replace('_', ' ')} '{name}' "
            "but the YAML has no entry for it",
            "gone": f"the YAML lists {section[:-1].replace('_', ' ')} '{name}', "
            "which the agent no longer accepts",
            "malformed": name,
            "unsent": f"{NOT_AGENT} lists '{name}', which nothing builds any more",
            "accepted": f"{NOT_AGENT} lists '{name}', which the agent does accept",
        }[kind]
        lines.append(f"  - {what}")
    lines += [
        "",
        "This is not a broken build of your code: the inventory is out of date.",
        "To fix it:",
        f"  1. Open {yaml_path} in the sysmanage repository.",
        "  2. For each missing name, add an entry under the section shown, with",
        "     can_do, runs_as, validates, deliberate_rce and review_notes, filled",
        "     in by reading the handler named in the generated page.",
        "  3. Delete each entry the agent no longer accepts, and each not_agent_commands",
        "     entry named above; fill in any field named as missing.",
        f"  4. Run: make command-inventory   (rewrites {DOC_PATH})",
        "  5. Commit both files in the sysmanage repository.  Nothing in",
        "     sysmanage-agent or sysmanage-professional-plus needs a commit.",
    ]
    return "\n".join(lines)


def explain_stale(doc_path: Path) -> str:
    """The failure message for a stale page."""
    return "\n".join(
        [
            f"[FAIL] {doc_path} is stale: the code or the YAML changed since it was made.",
            "This is not a broken build: the generated page needs regenerating.",
            "To fix it:",
            "  1. Make sure sysmanage-agent (and, if you have it, sysmanage-professional-plus)",
            "     are checked out beside sysmanage and up to date.",
            "  2. Run: make command-inventory",
            f"  3. Read the diff of {doc_path}: a new sender with no role check, a new",
            "     command, or a command no longer sent is a security finding to review.",
            "  4. Commit the page in the sysmanage repository.",
        ]
    )


def scanned_marker(text: str):
    """The repositories a page says it was made from."""
    for line in text.splitlines():
        if line.startswith("<!-- scanned: "):
            return line
    return None


def check(inventory: Inventory, data: dict, yaml_path: Path, doc_path: Path) -> int:
    """0 when the YAML and the page are current; 1 with fix steps otherwise."""
    status = 0
    problems = yaml_problems(inventory, data)
    if problems:
        print(explain_yaml(problems, yaml_path))
        status = 1
    page = render(inventory, data)
    current = doc_path.read_text(encoding="utf-8") if doc_path.is_file() else ""
    compared = not current or scanned_marker(current) == scanned_marker(page)
    if not compared:
        print(
            f"[SKIP] {doc_path} was made from other repositories "
            f"({scanned_marker(current)}); not compared for staleness here."
        )
    elif current != page:
        print(explain_stale(doc_path))
        status = 1
    if status == 0:
        checked = (
            f"{yaml_path} and {doc_path} match" if compared else f"{yaml_path} matches"
        )
        print(f"[OK] {checked} the code.")
    return status


# -- command line -----------------------------------------------------------------------


def parse_args(argv):
    """The command line."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--agent-repo", default=str(REPO.parent / "sysmanage-agent"))
    parser.add_argument("--proplus-repo", default=None)
    parser.add_argument("--server-repo", default=str(REPO))
    parser.add_argument("--yaml", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--check", action="store_true")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    """Generate the page, or check it."""
    args = parse_args(argv)
    server = Path(args.server_repo)
    yaml_path = Path(args.yaml) if args.yaml else server / YAML_PATH
    doc_path = Path(args.output) if args.output else server / DOC_PATH
    agent = Path(args.agent_repo)
    if not (agent / "src" / "sysmanage_agent").is_dir():
        print(
            f"[SKIP] command inventory: no sysmanage-agent checkout at {agent}, so there "
            "is nothing to inventory.  Pass --agent-repo DIR to check it."
        )
        return 0
    proplus = Path(args.proplus_repo) if args.proplus_repo else None
    if proplus is not None and not (proplus / "module-source").is_dir():
        print(
            f"[SKIP] no Pro+ engines at {proplus}/module-source; scanning without them."
        )
        proplus = None
    if proplus is None:
        print(
            "[INFO] Pro+ engines not scanned (pass --proplus-repo DIR to include them)."
        )
    inventory = Inventory(agent, server, proplus)
    data = load_yaml(yaml_path)
    if args.check:
        return check(inventory, data, yaml_path, doc_path)
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(render(inventory, data), encoding="utf-8")
    print(
        f"[OK] wrote {doc_path}: {len(inventory.commands)} commands accepted, "
        f"{len(inventory.senders.sites)} sent by name, "
        f"{len(inventory.accepted_not_sent())} accepted but never sent, "
        f"{len(inventory.sent_not_accepted(data[NOT_AGENT]))} sent but not accepted."
    )
    problems = yaml_problems(inventory, data)
    if problems:
        print(explain_yaml(problems, yaml_path))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
