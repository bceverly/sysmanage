# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An engine downloaded after startup is not running until SysManage restarts.

Written after 2026-12-05: the update swapped vuln_engine 2.0.50 onto disk and
re-imported it from the same path, which returns the library the process had
already mapped.  The server ran 2.0.49 for hours and nothing said so.  Now the
update pass logs it once, and the module-compat API (and so the banner) lists
each such engine for administrators until a restart loads it (ROADMAP 28.15).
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
    """Write ``<code>_3.x/<code>.py`` + metadata.json; return the module path."""
    bundle = os.path.join(str(modules_dir), f"{code}_3.x")
    os.makedirs(bundle, exist_ok=True)
    with open(os.path.join(bundle, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump({"code": code, "version": version}, fh)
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

    def test_newer_on_disk_is_pending(self, tmp_path):
        loader = ModuleLoader()
        path = _install(tmp_path, "rst_alpha", "2.0.51")
        assert _load(loader, "rst_alpha", path)
        # The update swaps the bundle and re-imports from the SAME path: the
        # process still runs 2.0.51.
        _install(tmp_path, "rst_alpha", "2.0.52")
        assert _load(loader, "rst_alpha", path)
        [item] = engine_restart.pending_restart()
        assert (item.code, item.loaded_version, item.available_version) == (
            "rst_alpha",
            "2.0.51",
            "2.0.52",
        )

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

        async def _update():
            _install(tmp_path, "rst_alpha", "2.0.52")
            _install(tmp_path, "rst_beta", "1.0.2")
            return {"rst_alpha": _load(loader, "rst_alpha", path_a)} | {
                "rst_beta": _load(loader, "rst_beta", path_b)
            }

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
        }

    def test_non_admin_gets_none(self, tmp_path):
        self._make_pending(tmp_path)
        assert self._call(is_admin=False).restart_pending == []

    def test_nothing_pending_after_restart(self, tmp_path):
        self._make_pending(tmp_path)
        engine_restart.reset()
        assert self._call(is_admin=True).restart_pending == []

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
