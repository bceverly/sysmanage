# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/check_login_only_routes.py: a command-sending route checks a role
or is listed with a reason (ROADMAP 28.5)."""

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


check = _load("check_login_only_routes")

SERVER = {
    "backend/__init__.py": "",
    "backend/websocket/__init__.py": "",
    "backend/websocket/messages.py": """
        from enum import Enum

        class CommandType(str, Enum):
            DO_X = "do_x"
            REPORT = "report"

        def create_command_message(command_type, parameters=None):
            return (command_type, parameters)
    """,
    "backend/services/__init__.py": "",
    "backend/services/jobs.py": """
        from backend.websocket.messages import CommandType

        def run(db, host):
            queue_command(db, host, CommandType.DO_X, {})
    """,
    "backend/api/__init__.py": "",
    "backend/api/routes.py": """
        from fastapi import APIRouter, Depends
        from backend.services import jobs
        from backend.websocket.messages import CommandType, create_command_message

        router = APIRouter()

        def _require(user):
            if not user.has_role(SecurityRoles.DO_IT):
                raise PermissionError()

        def _run(db, user):
            _require(user)
            return create_command_message(command_type=CommandType.DO_X)

        @router.post("/checked-one-helper-down")
        def checked(db=None, current_user=Depends(require_authenticated_user)):
            return _run(db, current_user)

        @router.post("/report")
        def report(current_user=Depends(require_authenticated_user)):
            return create_command_message(command_type=CommandType.REPORT)

        @router.post("/through-common-name")
        def through(db=None, current_user=Depends(require_authenticated_user)):
            return jobs.run(db, "h")
    """,
}


@pytest.fixture(name="server")
def fixture_server(tmp_path):
    root = tmp_path / "server"
    for rel, text in SERVER.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(
        yaml.safe_dump({"commands": {"do_x": {}, "report": {}}, "message_types": {}}),
        encoding="utf-8",
    )
    return root, inventory


def _found(server):
    root, inventory = server
    return check.unguarded_routes(root, None, inventory)


def test_a_check_one_helper_down_counts(server):
    """``_run`` calls ``_require``: the route is checked, not login-only."""
    routes = {route for route, _ in _found(server)}
    assert "POST /checked-one-helper-down" not in routes


def test_a_route_behind_a_common_name_is_found(server):
    """``jobs.run`` is a name too common to follow by name alone, but the
    module-qualified call can mean only that function."""
    routes = {route for route, _ in _found(server)}
    assert "POST /through-common-name" in routes
    assert "POST /report" in routes


def test_an_unlisted_route_fails_and_a_listed_one_passes(server):
    found = _found(server)
    issues = check.problems(found, [], with_proplus=False)
    assert len(issues) == 2
    assert all(i.startswith("no role check and not listed") for i in issues)
    listed = [
        {"route": route, "where": where, "reason": "Resend only."}
        for route, where in found
    ]
    assert not check.problems(found, listed, with_proplus=False)


def test_a_stale_or_unexplained_entry_fails(server):
    found = _found(server)
    listed = [
        {"route": route, "where": where, "reason": ""} for route, where in found
    ] + [{"route": "POST /gone", "where": "sysmanage/x.py:gone", "reason": "r"}]
    issues = check.problems(found, listed, with_proplus=False)
    assert sum(i.startswith("no reason given") for i in issues) == 2
    assert any("no longer a command-sending route" in i for i in issues)


def test_proplus_entries_are_not_judged_without_the_engines():
    listed = [
        {
            "route": "DELETE /m/{id}",
            "where": "sysmanage-professional-plus/module-source/e.pxi:f",
            "reason": "r",
        }
    ]
    assert not check.problems({}, listed, with_proplus=False)
    assert check.problems({}, listed, with_proplus=True)


def test_the_real_tree_passes():
    """The checked-in list matches the server code."""
    assert check.main([]) == 0
