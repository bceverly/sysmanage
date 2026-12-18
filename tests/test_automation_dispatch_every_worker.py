# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every worker registers the automation engine's send function (2026-12-18).

The automation schedule loop runs on the leader worker only, and it used to
be the only place the engine learned how to send a run.  An approval decided
on any other worker then found no dispatcher and its run was never sent.
Mounting the routes -- which every worker does -- now registers it.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from backend.api import proplus_routes_mounts as mounts
from backend.services.proplus_dispatch import queue_automation_execution


def _engine(**extra):
    info = {"provides_routes": True, "version": "test"}
    return SimpleNamespace(
        get_module_info=lambda: info,
        get_automation_router=lambda **_kwargs: MagicMock(),
        **extra,
    )


def _mount(monkeypatch, engine):
    monkeypatch.setattr(mounts.module_loader, "get_module", lambda _code: engine)
    monkeypatch.setattr(
        mounts, "call_engine_router", lambda _code, factory, **kw: factory(**kw)
    )
    return mounts.mount_automation_routes(MagicMock())


def test_mounting_registers_the_send_function_on_this_worker(monkeypatch):
    register = MagicMock()
    assert _mount(monkeypatch, _engine(register_dispatch=register)) is True
    register.assert_called_once_with(queue_automation_execution)


def test_an_engine_built_before_register_dispatch_still_mounts(monkeypatch):
    assert _mount(monkeypatch, _engine()) is True
