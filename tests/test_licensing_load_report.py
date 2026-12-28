# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server tells the license server which Pro+ engine and plugin versions
it runs (backend/licensing/load_report.py, ROADMAP 28.14 incident runbook):
two headers on the version check it already makes, a random per-install id,
and an off switch in sysmanage.yaml."""

import os
from unittest.mock import patch

from backend.licensing import load_report

PLATFORM = {"platform": "linux", "architecture": "x86_64", "python_version": "3.12"}


def _config(report=None):
    cfg = {"license": {"key": "LICENSE-KEY"}}
    if report is not None:
        cfg["license"]["report_loaded_modules"] = report
    return cfg


def test_loaded_header_is_sorted_and_drops_odd_entries():
    value = load_report.loaded_header(
        {"vuln_engine": "2.0.72", "health_engine": "1.0.3", "../x": "1", "bad": "1 2"},
        {"vuln_engine": "2.0.72", "fleet_engine": None},
    )
    assert value == "health_engine=1.0.3,plugin:vuln_engine=2.0.72,vuln_engine=2.0.72"
    assert load_report.loaded_header({}, {}) is None


def test_instance_id_is_random_kept_and_private(tmp_path):
    first = load_report.instance_id(str(tmp_path))
    assert first and len(first) == 36
    assert load_report.instance_id(str(tmp_path)) == first
    path = tmp_path / load_report.INSTANCE_FILE
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    path.write_text("not valid!\n", encoding="utf-8")
    assert load_report.instance_id(str(tmp_path)) not in (None, first)


def test_instance_id_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert load_report.instance_id(str(blocker)) is None


def test_headers_and_the_off_switch(tmp_path):
    with patch("backend.licensing.load_report.get_config", return_value=_config()):
        out = load_report.headers({"vuln_engine": "2.0.72"}, {}, str(tmp_path))
    assert out["X-Loaded-Modules"] == "vuln_engine=2.0.72"
    assert len(out["X-Server-Instance"]) == 36
    with patch("backend.licensing.load_report.get_config", return_value=_config(False)):
        assert not load_report.headers({"vuln_engine": "2.0.72"}, {}, str(tmp_path))
    with patch("backend.licensing.load_report.get_config", return_value=_config()):
        assert not load_report.headers(
            {}, {}, str(tmp_path)
        )  # nothing loaded: nothing sent


class _Resp:
    status = 200

    async def json(self):
        return {"modules": [], "plugins": []}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class _Session:
    sent = []

    def get(self, _url, headers=None, timeout=None):  # noqa: ARG002
        _Session.sent.append(dict(headers or {}))
        return _Resp()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


async def _query(loader, tmp_path, cfg):
    _Session.sent = []
    with patch.object(
        loader, "_get_versions_url", return_value="https://lic/versions"
    ), patch.object(
        loader, "_get_modules_path", return_value=str(tmp_path)
    ), patch.object(
        loader, "_get_platform_info", return_value=PLATFORM
    ), patch(
        "backend.licensing.module_loader_mixin.get_config", return_value=cfg
    ), patch(
        "backend.licensing.load_report.get_config", return_value=cfg
    ), patch(
        "backend.licensing.module_loader_mixin.aiohttp.ClientSession",
        return_value=_Session(),
    ):
        await loader.query_server_versions()
    return _Session.sent[0]


async def test_the_version_check_carries_what_runs_here(tmp_path):
    from backend.licensing.module_loader import (  # pylint: disable=import-outside-toplevel
        ModuleLoader,
    )

    loader = ModuleLoader()
    loader.loaded_versions["vuln_engine"] = "2.0.72"
    loader._plugin_loader.noted_versions["vuln_engine"] = (
        "2.0.72"  # pylint: disable=protected-access
    )
    sent = await _query(loader, tmp_path, _config())
    assert sent["X-License-Key"] == "LICENSE-KEY"
    assert sent["X-Loaded-Modules"] == "plugin:vuln_engine=2.0.72,vuln_engine=2.0.72"
    assert (
        sent["X-Server-Instance"] == (tmp_path / ".server-instance").read_text().strip()
    )

    sent = await _query(loader, tmp_path, _config(False))
    assert "X-Loaded-Modules" not in sent and "X-Server-Instance" not in sent


async def test_note_engine_loaded_and_unload_track_the_signed_version(tmp_path):
    from backend.licensing.module_loader import (  # pylint: disable=import-outside-toplevel
        ModuleLoader,
    )

    loader = ModuleLoader()
    with patch(
        "backend.licensing.module_loader.engine_floor.manifest_identity",
        return_value=("2.0.72", None),
    ), patch("backend.licensing.module_loader.engine_floor.record"), patch.object(
        loader, "_get_modules_path", return_value=str(tmp_path)
    ):
        loader.note_engine_loaded(
            "vuln_engine", os.path.join(str(tmp_path), "x", "vuln_engine.so")
        )
    assert loader.loaded_versions == {"vuln_engine": "2.0.72"}
    loader._loaded_modules["vuln_engine"] = object()  # pylint: disable=protected-access
    assert loader.unload_module("vuln_engine")
    assert not loader.loaded_versions


async def test_a_failing_report_never_breaks_the_version_check(tmp_path):
    from backend.licensing.module_loader import (  # pylint: disable=import-outside-toplevel
        ModuleLoader,
    )

    loader = ModuleLoader()
    loader.loaded_versions["vuln_engine"] = "2.0.72"
    with patch(
        "backend.licensing.module_loader_mixin.load_report.headers",
        side_effect=RuntimeError("boom"),
    ):
        sent = await _query(loader, tmp_path, _config())
    assert sent == {"X-License-Key": "LICENSE-KEY"}
