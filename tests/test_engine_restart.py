# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which engine build this process runs, against the one on disk.

Written after 2026-12-05: the update swapped vuln_engine 2.0.50 onto disk and
re-imported it from the same path, which returns the library the process had
already mapped.  The server ran 2.0.49 for hours and nothing said so.  Since
2026-12-19 every load runs from a per-build runtime copy and the live swap
(engine_swap) takes a new build in while the server runs; a restart is
reported only where nothing swaps (operator tooling) or a swap was refused.
"""

import json
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.licensing import engine_restart
from backend.licensing.module_loader import ModuleLoader


@pytest.fixture(autouse=True)
def _fresh_process():
    """Each test starts as a freshly started server process."""
    engine_restart.reset()
    yield
    engine_restart.reset()
    for code in ("rst_alpha", "rst_beta"):
        sys.modules.pop(code, None)


def _install(modules_dir, code: str, version: str) -> str:
    """Write ``<code>_3.x/<code>.py`` + metadata + manifest; the module path."""
    bundle = os.path.join(str(modules_dir), f"{code}_3.x")
    os.makedirs(bundle, exist_ok=True)
    with open(os.path.join(bundle, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump({"code": code, "version": version}, fh)
    with open(os.path.join(bundle, "MANIFEST.json"), "w", encoding="utf-8") as fh:
        json.dump({"module_code": code, "version": version}, fh)
    path = os.path.join(bundle, f"{code}.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f'__version__ = "{version}"\n')
    return path


def _load(loader: ModuleLoader, code: str, path: str) -> bool:
    """The real loader gate, minus signatures and the migration check."""
    with patch("backend.licensing.module_loader.verify_module_dir"), patch.object(
        loader, "_check_migration_compatibility", return_value=True
    ), patch.object(loader, "_inject_module_translator"):
        return loader._load_module_from_path(code, path)


class TestPendingRestart:
    def test_loaded_equals_on_disk_means_nothing_pending(self, tmp_path):
        loader = ModuleLoader()
        assert _load(loader, "rst_alpha", _install(tmp_path, "rst_alpha", "2.0.51"))
        assert not engine_restart.pending_restart()

    def test_loads_run_from_a_runtime_copy(self, tmp_path):
        loader = ModuleLoader()
        path = _install(tmp_path, "rst_alpha", "2.0.51")
        assert _load(loader, "rst_alpha", path)
        entry = engine_restart.loaded("rst_alpha")
        assert os.sep + ".runtime" + os.sep in entry.path
        assert entry.live_dir == os.path.realpath(os.path.dirname(path))
        assert entry.version == "2.0.51" and entry.fingerprint

    def test_newer_on_disk_is_pending_without_live_swap(self, tmp_path):
        loader = ModuleLoader()
        assert _load(loader, "rst_alpha", _install(tmp_path, "rst_alpha", "2.0.51"))
        _install(tmp_path, "rst_alpha", "2.0.52")  # operator tooling: no watcher
        [item] = engine_restart.pending_restart()
        assert (item.code, item.loaded_version, item.available_version) == (
            "rst_alpha",
            "2.0.51",
            "2.0.52",
        )

    def test_live_swap_means_no_restart_is_asked_for(self, tmp_path):
        loader = ModuleLoader()
        assert _load(loader, "rst_alpha", _install(tmp_path, "rst_alpha", "2.0.51"))
        engine_restart.set_live_swap(True)
        _install(tmp_path, "rst_alpha", "2.0.52")
        assert not engine_restart.pending_restart()
        [(code, _entry, _digest)] = engine_restart.changed_on_disk()
        assert code == "rst_alpha"

    def test_a_refused_swap_is_pending_with_its_reason(self, tmp_path):
        loader = ModuleLoader()
        live = _install(tmp_path, "rst_alpha", "2.0.51")
        assert _load(loader, "rst_alpha", live)
        engine_restart.set_live_swap(True)
        _install(tmp_path, "rst_alpha", "2.0.52")
        [(_code, _entry, digest)] = engine_restart.changed_on_disk()
        engine_restart.block("rst_alpha", digest, "no room for a copy")
        [item] = engine_restart.pending_restart()
        assert item.reason == "no room for a copy"
        # A different build on disk is not covered by that refusal.
        _install(tmp_path, "rst_alpha", "2.0.53")
        assert not engine_restart.pending_restart()

    def test_a_reload_from_the_same_live_path_runs_the_new_build(self, tmp_path):
        loader = ModuleLoader()
        path = _install(tmp_path, "rst_alpha", "2.0.51")
        assert _load(loader, "rst_alpha", path)
        _install(tmp_path, "rst_alpha", "2.0.52")
        assert _load(loader, "rst_alpha", path)  # same live path, new copy
        assert loader.get_module("rst_alpha").__version__ == "2.0.52"
        assert engine_restart.loaded("rst_alpha").version == "2.0.52"
        assert not engine_restart.pending_restart()

    def test_a_restart_clears_it(self, tmp_path):
        loader = ModuleLoader()
        path = _install(tmp_path, "rst_alpha", "2.0.51")
        assert _load(loader, "rst_alpha", path)
        _install(tmp_path, "rst_alpha", "2.0.52")
        assert engine_restart.pending_restart()
        engine_restart.reset()  # a new process ...
        assert _load(ModuleLoader(), "rst_alpha", path)  # ... loads 2.0.52
        assert not engine_restart.pending_restart()

    def test_a_load_from_a_new_path_really_loads_new_code(self, tmp_path):
        engine_restart.note_loaded(
            "rst_beta", _install(tmp_path / "a", "rst_beta", "1")
        )
        engine_restart.note_loaded(
            "rst_beta", _install(tmp_path / "b", "rst_beta", "2")
        )
        assert not engine_restart.pending_restart()

    def test_no_metadata_falls_back_to_the_module_version(self, tmp_path):
        path = tmp_path / "rst_gamma.py"
        path.write_text("", encoding="utf-8")
        module = MagicMock(__version__="3.0")
        engine_restart.note_loaded("rst_gamma", str(path), module)
        assert not engine_restart.pending_restart()  # nothing on disk to compare


class TestUpdatePassWarnsOnce:
    @pytest.mark.asyncio
    async def test_one_warning_naming_every_engine(self, tmp_path):
        loader = ModuleLoader()
        path_a = _install(tmp_path, "rst_alpha", "2.0.51")
        path_b = _install(tmp_path, "rst_beta", "1.0.1")
        assert _load(loader, "rst_alpha", path_a)
        assert _load(loader, "rst_beta", path_b)

        async def _update():  # downloads onto disk; nothing swaps (tooling)
            _install(tmp_path, "rst_alpha", "2.0.52")
            _install(tmp_path, "rst_beta", "1.0.2")
            return {"rst_alpha": True, "rst_beta": True}

        with patch.object(
            loader, "update_modules", new=AsyncMock(side_effect=_update)
        ), patch.object(engine_restart, "logger") as log:
            await loader.check_and_update_on_startup()
        log.warning.assert_called_once()
        message = log.warning.call_args.args[0] % log.warning.call_args.args[1:]
        assert "rst_alpha 2.0.51 -> 2.0.52" in message
        assert "rst_beta 1.0.1 -> 1.0.2" in message
        assert "Restart SysManage" in message

    @pytest.mark.asyncio
    async def test_no_warning_when_up_to_date(self, tmp_path):
        loader = ModuleLoader()
        assert _load(loader, "rst_alpha", _install(tmp_path, "rst_alpha", "2.0.51"))
        with patch.object(
            loader, "update_modules", new=AsyncMock(return_value={})
        ), patch.object(engine_restart, "logger") as log:
            await loader.check_and_update_on_startup()
        log.warning.assert_not_called()


class TestUpdateComparesTheInstalledBuild:
    """2026-12-19: the update pass compared the license server's version with
    the download record only and replaced a newer hand-installed build
    (vuln_engine 2.0.64) with an older download (2.0.63)."""

    def _version(self, tmp_path, cached):
        loader = ModuleLoader()
        _install(tmp_path, "rst_alpha", "2.0.64")
        with patch.object(
            loader, "_get_modules_path", return_value=str(tmp_path)
        ), patch.object(
            loader, "_get_platform_info", return_value={"python_version": "3.x"}
        ), patch.object(
            loader, "_get_cached_module_version", return_value=cached
        ):
            return loader._local_module_version(  # pylint: disable=protected-access
                "rst_alpha"
            )

    def test_newer_install_wins_over_the_record(self, tmp_path):
        assert self._version(tmp_path, "2.0.63") == "2.0.64"

    def test_no_record_uses_the_install(self, tmp_path):
        assert self._version(tmp_path, None) == "2.0.64"

    def test_newer_record_wins(self, tmp_path):
        assert self._version(tmp_path, "2.0.70") == "2.0.70"


class TestApiListsThemForAdministrators:
    @staticmethod
    def _call(is_admin: bool):
        # pylint: disable=import-outside-toplevel
        from backend.api import license_management

        with patch.object(
            license_management, "_is_admin", return_value=is_admin
        ), patch(
            "backend.licensing.migration_compat.refresh_incompatibilities",
            return_value=[],
        ), patch.object(
            license_management, "sessionmaker"
        ):
            return license_management.get_module_compatibility(
                current_user="admin@example.com"
            )

    def _make_pending(self, tmp_path):
        engine_restart.note_loaded(
            "rst_alpha", _install(tmp_path, "rst_alpha", "2.0.51")
        )
        _install(tmp_path, "rst_alpha", "2.0.52")

    def test_admin_gets_the_list(self, tmp_path):
        self._make_pending(tmp_path)
        [entry] = self._call(is_admin=True).restart_pending
        assert entry.model_dump() == {
            "code": "rst_alpha",
            "loaded_version": "2.0.51",
            "available_version": "2.0.52",
            "reason": "",
        }

    def test_non_admin_gets_none(self, tmp_path):
        self._make_pending(tmp_path)
        assert self._call(is_admin=False).restart_pending == []

    def test_nothing_pending_after_restart(self, tmp_path):
        self._make_pending(tmp_path)
        engine_restart.reset()
        assert self._call(is_admin=True).restart_pending == []

    def test_admin_sees_swaps_others_do_not(self):
        # pylint: disable=import-outside-toplevel
        from backend.licensing import engine_swap

        engine_swap.reset()
        try:
            engine_swap._record(  # pylint: disable=protected-access
                "rst_alpha", "2.0.51", "2.0.52", engine_swap.STATE_SWAPPED
            )
            [swap] = self._call(is_admin=True).engine_swaps
            assert (swap.code, swap.from_version, swap.to_version, swap.state) == (
                "rst_alpha",
                "2.0.51",
                "2.0.52",
                "swapped",
            )
            assert swap.pid == os.getpid()
            assert self._call(is_admin=False).engine_swaps == []
        finally:
            engine_swap.reset()

    def test_is_admin_reads_the_user(self):
        # pylint: disable=import-outside-toplevel
        from backend.api.license_management import _is_admin

        session = MagicMock()
        query = session.query.return_value.filter.return_value
        query.first.return_value = MagicMock(is_admin=True)
        assert _is_admin(session, "a@example.com") is True
        query.first.return_value = MagicMock(is_admin=False)
        assert _is_admin(session, "a@example.com") is False
        query.first.return_value = None
        assert _is_admin(session, "a@example.com") is False
