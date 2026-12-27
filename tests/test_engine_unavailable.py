# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Entitled engines with no build for this server (engine_unavailable).

2026-12-26 (Bryan): the license server no longer serves legacy builds (an
old abi3 build to a BSD on a Python with no exact build); it names the
entitled engines it has no build of, and administrators see them in the
console instead of a feature that is silently missing."""

import json
from unittest.mock import patch

from backend.licensing import engine_unavailable

PLATFORM = {"platform": "freebsd", "architecture": "x86_64", "python_version": "3.13"}
FROM_SERVER = [
    {
        "code": "vuln_engine",
        "reason": "no_build_for_platform",
        "message": "No build of vuln_engine for freebsd/x86_64 on Python 3.13 yet.",
    }
]


def test_record_and_load(tmp_path):
    saved = engine_unavailable.record(str(tmp_path), FROM_SERVER, PLATFORM)
    assert saved == engine_unavailable.load(str(tmp_path))
    assert saved == [
        {
            "code": "vuln_engine",
            "reason": "no_build_for_platform",
            "message": FROM_SERVER[0]["message"],
            "platform": "freebsd",
            "architecture": "x86_64",
            "python_version": "3.13",
        }
    ]


def test_an_older_license_server_clears_the_list(tmp_path):
    engine_unavailable.record(str(tmp_path), FROM_SERVER, PLATFORM)
    assert engine_unavailable.record(str(tmp_path), None, PLATFORM) == []
    assert engine_unavailable.load(str(tmp_path)) == []


def test_malformed_entries_are_dropped(tmp_path):
    bad = [{"code": "../etc"}, {"code": 7}, "x", {"code": "A" * 80}, FROM_SERVER[0]]
    saved = engine_unavailable.record(str(tmp_path), bad, PLATFORM)
    assert [e["code"] for e in saved] == ["vuln_engine"]


def test_missing_or_garbled_file_is_empty(tmp_path):
    assert engine_unavailable.load(str(tmp_path)) == []
    (tmp_path / engine_unavailable.FILE_NAME).write_text("{", encoding="utf-8")
    assert engine_unavailable.load(str(tmp_path)) == []
    (tmp_path / engine_unavailable.FILE_NAME).write_text(
        json.dumps({"unavailable": "x"}), encoding="utf-8"
    )
    assert engine_unavailable.load(str(tmp_path)) == []


def test_unwritable_directory_does_not_raise(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    saved = engine_unavailable.record(str(blocker), FROM_SERVER, PLATFORM)
    assert [e["code"] for e in saved] == ["vuln_engine"]


class _Resp:
    status = 200

    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


class _Session:
    def __init__(self, body):
        self.body = body

    def get(self, _url, headers=None, timeout=None):  # noqa: ARG002
        return _Resp(self.body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


async def test_the_version_check_records_what_the_license_server_names(tmp_path):
    from backend.licensing.module_loader import (  # pylint: disable=import-outside-toplevel
        ModuleLoader,
    )

    loader = ModuleLoader()
    body = {"modules": [], "plugins": [], "unavailable": FROM_SERVER}
    with patch.object(
        loader, "_get_versions_url", return_value="https://lic/versions"
    ), patch.object(
        loader, "_get_modules_path", return_value=str(tmp_path)
    ), patch.object(
        loader, "_get_platform_info", return_value=PLATFORM
    ), patch(
        "backend.licensing.module_loader_mixin.get_config",
        return_value={"license": {"key": "LICENSE-KEY"}},
    ), patch(
        "backend.licensing.module_loader_mixin.aiohttp.ClientSession",
        return_value=_Session(body),
    ):
        result = await loader.query_server_versions()
    assert [e["code"] for e in result["unavailable"]] == ["vuln_engine"]
    assert [e["code"] for e in engine_unavailable.load(str(tmp_path))] == [
        "vuln_engine"
    ]


def _compat(is_admin: bool, tmp_path, loaded: bool):
    # pylint: disable=import-outside-toplevel
    from backend.api import license_management
    from backend.licensing.module_loader import module_loader

    engine_unavailable.record(str(tmp_path), FROM_SERVER, PLATFORM)
    with patch.object(license_management, "_is_admin", return_value=is_admin), patch(
        "backend.licensing.migration_compat.refresh_incompatibilities",
        return_value=[],
    ), patch.object(license_management, "sessionmaker"), patch.object(
        module_loader, "_get_modules_path", return_value=str(tmp_path)
    ), patch.object(
        module_loader, "is_module_loaded", return_value=loaded
    ):
        return license_management.get_module_compatibility(
            current_user="admin@example.com"
        )


def test_module_compat_lists_them_for_administrators(tmp_path):
    [entry] = _compat(True, tmp_path, loaded=True).unavailable_engines
    assert entry.code == "vuln_engine"
    assert entry.installed is True
    assert (entry.platform, entry.architecture, entry.python_version) == (
        "freebsd",
        "x86_64",
        "3.13",
    )
    assert (
        _compat(True, tmp_path, loaded=False).unavailable_engines[0].installed is False
    )


def test_module_compat_lists_nothing_for_others(tmp_path):
    assert _compat(False, tmp_path, loaded=False).unavailable_engines == []


async def test_nothing_unavailable_leaves_the_key_out_and_clears_the_list(tmp_path):
    from backend.licensing.module_loader import (  # pylint: disable=import-outside-toplevel
        ModuleLoader,
    )

    engine_unavailable.record(str(tmp_path), FROM_SERVER, PLATFORM)
    loader = ModuleLoader()
    with patch.object(
        loader, "_get_versions_url", return_value="https://lic/versions"
    ), patch.object(
        loader, "_get_modules_path", return_value=str(tmp_path)
    ), patch.object(
        loader, "_get_platform_info", return_value=PLATFORM
    ), patch(
        "backend.licensing.module_loader_mixin.get_config",
        return_value={"license": {"key": "LICENSE-KEY"}},
    ), patch(
        "backend.licensing.module_loader_mixin.aiohttp.ClientSession",
        return_value=_Session({"modules": []}),
    ):
        result = await loader.query_server_versions()
    assert "unavailable" not in result
    assert not engine_unavailable.load(str(tmp_path))
