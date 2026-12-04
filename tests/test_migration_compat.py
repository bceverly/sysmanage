# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Unit tests for backend.licensing.migration_compat."""

from unittest.mock import MagicMock

import pytest

from backend.licensing.migration_compat import (
    KIND_RESTART_NEEDED,
    ModuleIncompatibility,
    _Registry,
    check_module_compatibility,
    clear_incompatibility,
    default_alembic_cfg_path,
    get_current_oss_revision,
    get_incompatibilities,
    is_at_or_above,
    missing_engine_detail,
    refresh_incompatibilities,
)


class TestRegistry:
    def test_record_and_all(self):
        reg = _Registry()
        entry = ModuleIncompatibility(
            module_code="x",
            required_revision="r1",
            required_revision_human="hr1",
            current_revision="r0",
        )
        reg.record(entry)
        assert reg.all() == [entry]

    def test_record_overwrites_same_code(self):
        reg = _Registry()
        reg.record(
            ModuleIncompatibility(
                module_code="x",
                required_revision="r1",
                required_revision_human=None,
                current_revision=None,
            )
        )
        reg.record(
            ModuleIncompatibility(
                module_code="x",
                required_revision="r2",
                required_revision_human=None,
                current_revision=None,
            )
        )
        all_entries = reg.all()
        assert len(all_entries) == 1
        assert all_entries[0].required_revision == "r2"

    def test_clear(self):
        reg = _Registry()
        reg.record(
            ModuleIncompatibility(
                module_code="x",
                required_revision="r1",
                required_revision_human=None,
                current_revision=None,
            )
        )
        reg.clear("x")
        assert reg.all() == []

    def test_clear_missing_is_noop(self):
        reg = _Registry()
        reg.clear("never-recorded")
        assert reg.all() == []


class TestGetCurrentOssRevision:
    def test_returns_first_row(self):
        session = MagicMock()
        result = MagicMock()
        result.fetchall.return_value = [("v3uchildist0",)]
        session.execute.return_value = result
        assert get_current_oss_revision(session) == "v3uchildist0"

    def test_returns_none_when_empty(self):
        session = MagicMock()
        result = MagicMock()
        result.fetchall.return_value = []
        session.execute.return_value = result
        assert get_current_oss_revision(session) is None

    def test_returns_none_when_table_missing(self):
        session = MagicMock()
        session.execute.side_effect = RuntimeError("relation does not exist")
        assert get_current_oss_revision(session) is None


class TestIsAtOrAbove:
    def test_none_current_is_never_compatible(self):
        # Without a real alembic config we still expect False quickly.
        assert is_at_or_above(None, "anything", "/nonexistent.ini") is False

    def test_equal_revisions_is_compatible(self, tmp_path):
        # Equal short-circuit fires before reading alembic config.
        assert is_at_or_above("rev1", "rev1", "/nonexistent.ini") is True

    def test_unreadable_alembic_cfg_returns_false(self):
        # current != target and no readable cfg → False (fail-closed for the
        # comparison itself; the caller then fail-opens at module load time).
        assert is_at_or_above("rev1", "rev2", "/nonexistent.ini") is False

    def test_ancestor_relationship_with_real_alembic(self):
        # Use the repo's own alembic config to verify ancestor walking.
        import os

        cfg = os.path.normpath(
            os.path.join(os.path.dirname(__file__), "..", "alembic.ini")
        )
        if not os.path.exists(cfg):
            pytest.skip("alembic.ini not present")
        # Head is its own ancestor
        assert is_at_or_above("v3uchildist0", "v3uchildist0", cfg) is True
        # Head should be at-or-above the original child_host migration
        assert is_at_or_above("v3uchildist0", "a1c2d3e4f5g6", cfg) is True

    def test_ancestry_read_from_any_working_directory(self, tmp_path, monkeypatch):
        # alembic.ini's script_location is relative; a process started outside
        # the install directory must still read the scripts (lab, 2026-12-04:
        # every engine with a minimum revision was refused).
        monkeypatch.chdir(tmp_path)
        cfg = default_alembic_cfg_path()
        assert is_at_or_above("v3uchildist0", "a1c2d3e4f5g6", cfg) is True


class TestCheckModuleCompatibility:
    def test_no_min_revision_clears_and_returns_none(self):
        clear_incompatibility("test_mod")
        session = MagicMock()
        result = check_module_compatibility(
            module_code="test_mod",
            module_info={"version": "1"},
            session=session,
            alembic_cfg_path="/nonexistent.ini",
        )
        assert result is None
        assert all(e.module_code != "test_mod" for e in get_incompatibilities())

    def test_incompatible_records_entry(self):
        clear_incompatibility("test_mod")
        session = MagicMock()
        # Empty alembic_version -> current is None -> incompatible
        result_obj = MagicMock()
        result_obj.fetchall.return_value = []
        session.execute.return_value = result_obj
        result = check_module_compatibility(
            module_code="test_mod",
            module_info={
                "min_oss_alembic_revision": "needed_rev",
                "min_oss_alembic_revision_human": "human-readable",
            },
            session=session,
            alembic_cfg_path="/nonexistent.ini",
        )
        assert result is not None
        assert result.module_code == "test_mod"
        assert result.required_revision == "needed_rev"
        assert result.required_revision_human == "human-readable"
        assert result.current_revision is None
        assert any(e.module_code == "test_mod" for e in get_incompatibilities())
        clear_incompatibility("test_mod")

    def test_compatible_clears_previous_entry(self):
        # First, record an incompatibility for this module.
        clear_incompatibility("test_mod_2")
        session = MagicMock()
        result_obj = MagicMock()
        result_obj.fetchall.return_value = []
        session.execute.return_value = result_obj
        check_module_compatibility(
            module_code="test_mod_2",
            module_info={"min_oss_alembic_revision": "needed"},
            session=session,
            alembic_cfg_path="/nonexistent.ini",
        )
        assert any(e.module_code == "test_mod_2" for e in get_incompatibilities())

        # Now check with a module that doesn't declare a min -- should clear.
        result = check_module_compatibility(
            module_code="test_mod_2",
            module_info={"version": "1"},
            session=session,
            alembic_cfg_path="/nonexistent.ini",
        )
        assert result is None
        assert all(e.module_code != "test_mod_2" for e in get_incompatibilities())


def _at(revision):
    """A session whose alembic_version row is ``revision``."""
    session = MagicMock()
    session.execute.return_value.fetchall.return_value = [(revision,)]
    return session


class TestRestartNeeded:
    """An engine refused at startup is only loaded by a restart.  2026-11-04:
    prod was migrated after the server started, the backup engine stayed off
    for a day, and the banner and the API both went on saying "migrate"."""

    INFO = {"min_oss_alembic_revision": "q77ossbackupkeys"}
    LICENSED = "Signed backups need the Professional+ backup engine"

    def _refuse(self):
        clear_incompatibility("backup_engine")
        cfg = default_alembic_cfg_path()
        assert check_module_compatibility(
            "backup_engine", self.INFO, _at("q75backuptagpolicy"), cfg
        )

    def test_a_migration_after_startup_asks_for_a_restart(self):
        self._refuse()
        assert "migrations" in missing_engine_detail("backup_engine", self.LICENSED)
        (entry,) = [
            e
            for e in refresh_incompatibilities(_at("q79cloudnodelete"))
            if e.module_code == "backup_engine"
        ]
        assert entry.kind == KIND_RESTART_NEEDED
        assert entry.current_revision == "q79cloudnodelete"
        detail = missing_engine_detail("backup_engine", self.LICENSED)
        assert "Restart the SysManage server" in detail
        clear_incompatibility("backup_engine")

    def test_still_pending_stays_pending(self):
        self._refuse()
        refresh_incompatibilities(_at("q76backupescrow"))
        (entry,) = [
            e for e in get_incompatibilities() if e.module_code == "backup_engine"
        ]
        assert entry.kind == "migration_pending"
        clear_incompatibility("backup_engine")

    def test_an_engine_that_is_not_refused_keeps_the_license_message(self):
        clear_incompatibility("backup_engine")
        assert missing_engine_detail("backup_engine", self.LICENSED) == self.LICENSED
