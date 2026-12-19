# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Remounting an engine's routes on a live swap (proplus_route_swap).

The new build's routes take the old ones' place in one list assignment, the
OpenAPI schema is rebuilt, and a mount that fails changes nothing."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from backend.api import proplus_route_swap
from backend.licensing.engine_swap import SwapAborted


@pytest.fixture(autouse=True)
def _fresh():
    proplus_route_swap.reset()
    yield
    proplus_route_swap.reset()


class _Engine:
    """Stands in for the loaded engine: what the mount function reads."""

    version = "1"
    fail = False
    mounts = True


def _mount(app):
    if _Engine.fail:
        raise RuntimeError("router factory broke")
    if not _Engine.mounts:
        return False
    router = APIRouter(prefix="/api/eng")
    version = _Engine.version

    @router.get("/version")
    def get_version():
        return {"version": version}

    app.include_router(router)
    return True


def _app():
    app = FastAPI()

    @app.get("/api/before")
    def before():
        return {}

    _Engine.version, _Engine.fail, _Engine.mounts = "1", False, True
    proplus_route_swap.mount_recorded(app, "eng", _mount)

    @app.get("/api/after")
    def after():
        return {}

    return app


def _paths(app):
    return [getattr(route, "path", "") for route in app.router.routes]


class TestRemount:
    def test_new_routes_replace_the_old_in_place(self):
        app = _app()
        client = TestClient(app)
        assert client.get("/api/eng/version").json() == {"version": "1"}
        order = _paths(app)
        _Engine.version = "2"
        assert proplus_route_swap.remount("eng") == 1
        assert client.get("/api/eng/version").json() == {"version": "2"}
        assert _paths(app) == order  # same place, no duplicates

    def test_openapi_is_rebuilt(self):
        app = _app()
        app.openapi()
        assert app.openapi_schema is not None
        proplus_route_swap.remount("eng")
        assert app.openapi_schema is None
        assert "/api/eng/version" in app.openapi()["paths"]

    def test_a_raising_mount_changes_nothing(self):
        app = _app()
        before = list(app.router.routes)
        _Engine.fail = True
        with pytest.raises(SwapAborted) as exc:
            proplus_route_swap.remount("eng")
        assert exc.value.reason == "routes_failed"
        assert app.router.routes == before

    def test_a_mount_that_adds_nothing_changes_nothing(self):
        app = _app()
        before = list(app.router.routes)
        _Engine.mounts = False
        with pytest.raises(SwapAborted):
            proplus_route_swap.remount("eng")
        assert app.router.routes == before

    def test_unknown_engine_is_a_no_op(self):
        _app()
        assert proplus_route_swap.remount("other") == 0

    def test_routes_of(self):
        _app()
        assert [r.path for r in proplus_route_swap.routes_of("eng")] == [
            "/api/eng/version"
        ]

    def test_on_swap_forgets_cached_factory_answers(self, monkeypatch):
        _app()
        calls = []
        from backend.api import (
            proplus_routes_mounts,
        )  # pylint: disable=import-outside-toplevel

        monkeypatch.setattr(
            proplus_routes_mounts, "forget_factory_answers", lambda: calls.append(1)
        )
        proplus_route_swap.on_swap("eng", None, None)
        assert calls == [1]
