# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/command_inventory.py (ROADMAP 28.1): each derivation on a small
fake agent / server / Pro+ tree, each ``--check`` failure mode, and the real
YAML against the real agent when it is checked out beside this repository."""

import importlib.util
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


scan = _load("command_inventory_scan")
senders_mod = _load("command_inventory_senders")
ci = _load("command_inventory")

AGENT_FILES = {
    "main.py": """
        from src.sysmanage_agent.core.delegators import Deleg
        from src.sysmanage_agent.operations.ops import Ops

        class SysManageAgent(Deleg):
            def __init__(self):
                self.ops = Ops(self)
    """,
    "src/sysmanage_agent/__init__.py": "",
    "src/sysmanage_agent/core/delegators.py": """
        class Deleg:
            async def do_x(self, parameters):
                \"\"\"Forward.\"\"\"
                return await self.ops.do_x(parameters)
    """,
    "src/sysmanage_agent/operations/ops.py": """
        import subprocess

        class Ops:
            def __init__(self, agent):
                self.agent = agent

            async def do_x(self, parameters):
                name = parameters.get("name")
                subprocess.run(["tool", name], check=False)
                return {"success": True}

            async def go(self):
                return {"success": True}
    """,
    "src/sysmanage_agent/core/agent_utils.py": """
        class MessageProcessor:
            def _get_command_handlers(self):
                return {
                    "do_x": self.agent.do_x,
                    "lam": lambda params: self.agent.ops.go(),
                    **self._more_handlers(),
                }

            def _more_handlers(self):
                return {"local": self._local}

            async def _local(self, parameters):
                return {"success": True}

            async def _dispatch_command(self, command_type, parameters):
                if command_type == "generic_command":
                    return await self._dispatch_command(
                        parameters.get("command_type"), parameters
                    )
                return await self._get_command_handlers()[command_type](parameters)
    """,
    "src/sysmanage_agent/communication/delivery_confirmation.py": """
        MESSAGE_TYPE = "message_stored"
    """,
    "src/sysmanage_agent/communication/message_handler_queue.py": """
        EXPRESS_COMMANDS = frozenset({"do_x"})
    """,
    "src/security/signed_command.py": """
        SIGNED_TYPES = frozenset({"command"})
    """,
    "src/sysmanage_agent/communication/message_handler.py": """
        from src.sysmanage_agent.communication import delivery_confirmation as delivery

        class MessageHandler:
            async def _dispatch_received_message(self, data):
                message_type = data.get("message_type")
                if message_type == "error":
                    await self._handle_error(data)
                    return True
                handler = self._handlers().get(message_type)
                if handler is not None:
                    await handler(data)
                    return False
                if message_type in self._confirm_types():
                    self._confirm(message_type, data)
                return False

            def _handlers(self):
                return {
                    "command": self._on_command,
                    "broadcast": self._on_broadcast,
                    delivery.MESSAGE_TYPE: self._on_stored,
                }

            def _confirm_types(self):
                return {"x_ack": "an ack"}

            def _confirm(self, message_type, data):
                return None

            async def _handle_error(self, data):
                code = data.get("error_type")
                if code == "host_gone":
                    return None
                return None

            async def _on_command(self, data):
                return None

            async def _on_broadcast(self, data):
                action = data.get("broadcast_action")
                if action == "banner":
                    return None
                return None

            def _on_stored(self, data):
                return None
    """,
}

SERVER_FILES = {
    "backend/__init__.py": "",
    "backend/websocket/messages.py": """
        from enum import Enum

        class CommandType(str, Enum):
            DO_X = "do_x"
            LAM = "lam"
            NEVER = "never_sent_member"

        class MessageType(str, Enum):
            BROADCAST = "broadcast"

        def create_command_message(command_type, parameters=None):
            return CommandMessage(command_type, parameters)
    """,
    "backend/api/routes.py": """
        from fastapi import APIRouter, Depends
        from pydantic import BaseModel
        from backend.websocket.messages import CommandType, create_command_message

        router = APIRouter(prefix="/x")

        class Req(BaseModel):
            command_type: CommandType

        @router.post("/do/{host_id}")
        def do_route(host_id, current_user=Depends(require_authenticated_user)):
            if not current_user.has_role(SecurityRoles.DO_IT):
                raise PermissionError()
            return create_command_message(command_type="do_x")

        @router.post("/ghost")
        def ghost(current_user=Depends(require_authenticated_user)):
            return create_command_message(command_type="ghost_cmd")

        @router.post("/wrapped")
        def wrapped(current_user=Depends(require_authenticated_user)):
            _require_admin(current_user)
            return create_command_message(
                command_type="generic_command",
                parameters={"command_type": "local", "parameters": {}},
            )

        @router.post("/any")
        def any_command(req: Req):
            return CommandMessage(req.command_type, {})

        def _require_admin(user):
            user.has_role(SecurityRoles.ADMIN)
    """,
    "backend/services/job.py": """
        from backend.websocket.messages import CommandType

        def nightly_tick(db):
            queue_command(db, "host", CommandType.LAM, {})
    """,
    "backend/api/broadcast.py": """
        from fastapi import APIRouter
        from backend.websocket.messages import MessageType

        router = APIRouter()

        @router.post("/broadcast")
        def broadcast():
            enqueue_message(message_type=MessageType.BROADCAST, message_data={})
    """,
    "backend/tests/test_ignored.py": """
        create_command_message(command_type="from_a_test")
    """,
}

PROPLUS_FILES = {
    "module-source/eng_engine/eng_engine.pyx": """
        cdef class Helper:
            pass

        def _require_manage(user):
            user.has_role(SecurityRoles.ENG)

        def get_eng_router():
            router = APIRouter(prefix="/v1/eng")

            @router.post("/go")
            async def go(current_user):
                _require_manage(current_user)
                return create_command_message(command_type="do_x")

            return router
    """,
}


def _write(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


@pytest.fixture(name="repos")
def fixture_repos(tmp_path):
    """A fake agent, server and Pro+ checkout."""
    return (
        _write(tmp_path / "agent", AGENT_FILES),
        _write(tmp_path / "server", SERVER_FILES),
        _write(tmp_path / "proplus", PROPLUS_FILES),
    )


def _entry(**overrides):
    entry = {
        "can_do": "Something.",
        "runs_as": "agent user",
        "validates": "nothing",
        "deliberate_rce": False,
        "review_notes": [],
    }
    entry.update(overrides)
    return entry


def _full_yaml(path: Path, drop=(), extra=(), **overrides) -> Path:
    commands = {n: _entry() for n in ("do_x", "lam", "local", "generic_command")}
    messages = {
        n: _entry()
        for n in ("command", "broadcast", "message_stored", "error", "x_ack")
    }
    for name in drop:
        commands.pop(name, None)
        messages.pop(name, None)
    for name in extra:
        commands[name] = _entry()
    commands.update(overrides)
    data = {"commands": commands, "message_types": messages}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _inventory(repos, proplus=True):
    agent, server, plus = repos
    return ci.Inventory(agent, server, plus if proplus else None)


# -- the agent ------------------------------------------------------------------


def test_command_table_follows_delegators_to_the_work(repos):
    """Handlers are resolved through the table, ** merges and delegators."""
    index = scan.build_index(repos[0], ["src", "main.py"], "agent")
    table = scan.command_table(index)
    assert set(table) == {"do_x", "lam", "local", "generic_command"}
    assert (
        table["do_x"].handler == "agent/src/sysmanage_agent/operations/ops.py:Ops.do_x"
    )
    assert [hop.qualname for hop in table["do_x"].chain] == ["Deleg.do_x", "Ops.do_x"]
    assert table["lam"].handler.endswith("ops.py:Ops.go")
    assert table["local"].handler.endswith("agent_utils.py:MessageProcessor._local")
    assert table["generic_command"].handler.endswith(
        "MessageProcessor._dispatch_command"
    )
    assert table["do_x"].express and not table["lam"].express


def test_message_table_finds_lookup_branch_and_confirmation_types(repos):
    """Message types come from the lookup table, ``==`` branches and ``in``."""
    index = scan.build_index(repos[0], ["src", "main.py"], "agent")
    table = scan.message_table(index)
    assert set(table) == {"command", "broadcast", "message_stored", "error", "x_ack"}
    assert table["command"].signed and not table["broadcast"].signed
    assert table["broadcast"].subtypes == ("banner",)
    assert table["error"].subtypes == ("host_gone",)
    assert table["error"].handler.endswith("MessageHandler._handle_error")
    assert table["x_ack"].handler.endswith("MessageHandler._confirm")


def test_unresolvable_handler_is_reported_not_guessed(tmp_path):
    """A handler the scan cannot follow says so, with its expression."""
    files = dict(AGENT_FILES)
    files["src/sysmanage_agent/core/agent_utils.py"] = """
        class MessageProcessor:
            def _get_command_handlers(self):
                return {"odd": make_handler()}
    """
    index = scan.build_index(_write(tmp_path, files), ["src", "main.py"], "agent")
    assert scan.command_table(index)["odd"].handler == "unresolved: make_handler()"


# -- the senders -------------------------------------------------------------------


def _sites(inventory, name):
    return inventory.senders.sites.get(name, [])


def test_route_sender_with_role(repos):
    """A literal command_type in a route: method, prefixed path and role."""
    inventory = _inventory(repos, proplus=False)
    (site,) = [s for s in _sites(inventory, "do_x") if "routes.py" in s.where]
    (context,) = site.contexts
    assert context.label == "POST /x/do/{host_id}"
    assert context.roles == ("DO_IT",)
    assert context.is_route


def test_guard_function_roles_and_generic_command_wrapper(repos):
    """A command inside generic_command is marked; a guard's role counts."""
    inventory = _inventory(repos, proplus=False)
    (site,) = _sites(inventory, "local")
    assert site.wrapped
    (context,) = site.contexts
    assert context.guards == ("_require_admin",)
    assert context.roles == ("ADMIN",)
    assert "generic_command" in inventory.senders.sites


def test_background_sender_and_enum_member(repos):
    """CommandType.X passed to a queueing helper, from a job with no route."""
    inventory = _inventory(repos, proplus=False)
    (site,) = _sites(inventory, "lam")
    (context,) = site.contexts
    assert not context.is_route
    assert context.label.startswith("no route found (no caller found)")
    assert context.checks() == "none found"


def test_sent_not_accepted_and_accepted_not_sent(repos):
    """Both directions are findings; test code is never scanned."""
    inventory = _inventory(repos, proplus=False)
    assert inventory.sent_not_accepted() == ["ghost_cmd"]
    assert "from_a_test" not in inventory.senders.sites
    agent_only = _write(repos[1].parent / "bare", {"backend/x.py": "X = 1\n"})
    bare = ci.Inventory(repos[0], agent_only, None)
    assert bare.accepted_not_sent() == ["do_x", "generic_command", "lam", "local"]


def test_any_command_type_sender_and_no_role_finding(repos):
    """A request field typed CommandType can send any member."""
    inventory = _inventory(repos, proplus=False)
    (site,) = inventory.senders.dynamic
    assert site.name == "any CommandType"
    assert site.contexts[0].label == "POST /x/any"
    page = ci.render(inventory, ci.load_yaml(repos[1] / "none.yaml"))
    findings = page.split("### Senders whose route checks no role", 1)[1]
    findings = findings.split("###", 1)[0]
    assert "POST /x/any" in findings and "POST /x/ghost" in findings
    assert "POST /x/do/{host_id}" not in findings


def test_message_type_senders(repos):
    """MessageType members and message_type= keywords are senders."""
    inventory = _inventory(repos, proplus=False)
    kinds = {site.kind for site in inventory.senders.message_sites["broadcast"]}
    assert kinds == {"MessageType", "message_type="}


def test_proplus_engine_through_its_python_form(repos):
    """A .pyx route nested in a router factory, guarded by a module function."""
    inventory = _inventory(repos, proplus=True)
    (site,) = [s for s in _sites(inventory, "do_x") if "eng_engine" in s.where]
    (context,) = site.contexts
    assert context.label == "POST /v1/eng/go"
    assert context.roles == ("ENG",)
    assert inventory.scanned[-1] == "sysmanage-professional-plus"


# -- the check -------------------------------------------------------------------------


def _run(repos, tmp_path, yaml_path, *extra):
    agent, server, _plus = repos
    doc = tmp_path / "page.md"
    argv = [
        "--agent-repo",
        str(agent),
        "--server-repo",
        str(server),
        "--yaml",
        str(yaml_path),
        "--output",
        str(doc),
        *extra,
    ]
    return ci.main(argv), doc


def test_generate_then_check_passes(repos, tmp_path, capsys):
    """A complete YAML and a fresh page pass."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml")
    assert _run(repos, tmp_path, yaml_path)[0] == 0
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 0
    assert "Pro+ engines not scanned" in capsys.readouterr().out


def test_check_fails_on_missing_entry(repos, tmp_path, capsys):
    """An accepted command without an entry fails, with numbered steps."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml", drop=("lam",))
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 1
    out = capsys.readouterr().out
    assert "accepts command 'lam' but the YAML has no entry" in out
    assert "  1. Open" in out and "make command-inventory" in out


def test_check_fails_on_entry_for_a_gone_command(repos, tmp_path, capsys):
    """An entry for something the agent no longer accepts fails."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml", extra=("retired",))
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 1
    assert "'retired', which the agent no longer accepts" in capsys.readouterr().out


def test_check_fails_on_malformed_entry(repos, tmp_path, capsys):
    """Missing fields and a bad severity are named."""
    bad = {"can_do": "x", "review_notes": [{"severity": "huge", "where": "a"}]}
    yaml_path = _full_yaml(tmp_path / "inv.yaml", lam=bad)
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 1
    out = capsys.readouterr().out
    assert "commands.lam has no 'runs_as'" in out
    assert "review_notes[1] has no 'note'" in out
    assert "severity is not one of" in out


def test_check_fails_on_stale_page(repos, tmp_path, capsys):
    """A page that no longer matches the code and YAML fails."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml")
    _status, doc = _run(repos, tmp_path, yaml_path)
    doc.write_text(doc.read_text(encoding="utf-8") + "hand edit\n", encoding="utf-8")
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 1
    assert "is stale" in capsys.readouterr().out


def test_check_skips_staleness_when_made_from_other_repositories(
    repos, tmp_path, capsys
):
    """A page made with Pro+ is not compared on a run without it."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml")
    _run(repos, tmp_path, yaml_path, "--proplus-repo", str(repos[2]))
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 0
    assert "[SKIP]" in capsys.readouterr().out


def test_missing_agent_repository_passes_and_says_so(tmp_path, capsys):
    """Without the agent there is nothing to inventory."""
    assert ci.main(["--check", "--agent-repo", str(tmp_path / "absent")]) == 0
    assert "no sysmanage-agent checkout" in capsys.readouterr().out


def test_not_agent_commands_are_listed_apart(repos, tmp_path, capsys):
    """A name excluded with a reason leaves "sent but not accepted"; an
    exclusion nothing builds any more fails the check."""
    yaml_path = _full_yaml(tmp_path / "inv.yaml")
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    data["not_agent_commands"] = {"ghost_cmd": "a test reason", "old": "gone"}
    yaml_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert _run(repos, tmp_path, yaml_path, "--check")[0] == 1
    assert "lists 'old', which nothing builds" in capsys.readouterr().out
    inventory = _inventory(repos, proplus=False)
    assert inventory.sent_not_accepted(data["not_agent_commands"]) == []


# -- the real repositories -----------------------------------------------------------

REAL_AGENT = REPO.parent / "sysmanage-agent"


@pytest.mark.skipif(
    not (REAL_AGENT / "src" / "sysmanage_agent").is_dir(),
    reason="sysmanage-agent is not checked out beside sysmanage",
)
def test_real_yaml_covers_what_the_real_agent_accepts():
    """security/command-inventory.yaml has one entry per accepted name."""
    index = scan.build_index(REAL_AGENT, ["src", "main.py"], "sysmanage-agent")
    data = ci.load_yaml(REPO / ci.YAML_PATH)
    assert set(data["commands"]) == set(scan.command_table(index))
    assert set(data["message_types"]) == set(scan.message_table(index))
    for section in ci.SECTIONS:
        for name, entry in data[section].items():
            assert not ci.entry_problems(section, name, entry)
