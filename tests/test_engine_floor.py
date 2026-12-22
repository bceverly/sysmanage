# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The engine version floor itself (backend/licensing/engine_floor.py).

The bundle-level attacks (a tampered byte, another key, a signed old version,
a replayed manifest) run through the real loader in
``test_engine_floor_bundles.py``; this file pins the rules.
"""

import base64
import json
import os

import pytest

from backend.licensing import engine_floor as ef
from backend.licensing.module_signature import (
    MANIFEST_NAME,
    PLUGIN_SIG_PREFIX,
    ModuleSignatureError,
)


@pytest.fixture
def mods(tmp_path):
    path = tmp_path / "modules"
    path.mkdir()
    return str(path)


class TestVersionOrder:
    def test_numeric_not_string_order(self):
        assert ef.version_tuple("1.0.19") > ef.version_tuple("1.0.8")

    def test_non_numeric_part_sorts_low(self):
        assert ef.version_tuple("1.0.x") < ef.version_tuple("1.0.0")


class TestCheckAndRecord:
    def test_no_floor_accepts_anything(self, mods):
        ef.check(mods, "vuln_engine", "0.0.1")

    def test_older_than_recorded_is_refused(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        with pytest.raises(ef.EngineDowngradeError, match="downgrade refused"):
            ef.check(mods, "vuln_engine", "2.0.63")

    def test_refusal_is_a_signature_error(self, mods):
        """Every existing ``except ModuleSignatureError`` keeps the old build."""
        assert issubclass(ef.EngineDowngradeError, ModuleSignatureError)

    def test_same_version_is_a_rebuild_and_allowed(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        ef.check(mods, "vuln_engine", "2.0.64")

    def test_newer_is_allowed_and_raises_the_floor(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        ef.check(mods, "vuln_engine", "2.0.65")
        ef.record(mods, "vuln_engine", "2.0.65")
        assert ef.load(mods)["vuln_engine"]["highest"] == "2.0.65"

    def test_the_floor_never_falls_by_recording(self, mods):
        ef.record(mods, "vuln_engine", "2.0.65")
        ef.record(mods, "vuln_engine", "2.0.10")
        assert ef.load(mods)["vuln_engine"]["highest"] == "2.0.65"

    def test_installed_version_raises_the_floor(self, mods):
        """A first download onto an install that predates the floor file."""
        with pytest.raises(ef.EngineDowngradeError):
            ef.check(mods, "vuln_engine", "2.0.1", installed="2.0.9")

    def test_missing_version_is_refused_once_a_floor_exists(self, mods):
        ef.record(mods, "vuln_engine", "1.0.0")
        with pytest.raises(ef.EngineDowngradeError):
            ef.check(mods, "vuln_engine", None)

    def test_signed_minimum_is_a_floor(self, mods):
        ef.record(mods, "vuln_engine", "2.0.5", minimum="2.0.4")
        ef.record(mods, "vuln_engine", "2.0.3")  # highest stays 2.0.5
        assert ef.floor_of(ef.load(mods)["vuln_engine"]) == "2.0.5"

    def test_engines_and_plugins_have_separate_floors(self, mods):
        ef.record(mods, ef.plugin_key("vuln_engine"), "9.0.0")
        ef.check(mods, "vuln_engine", "1.0.0")


class TestOperatorAllow:
    def test_allow_permits_that_version_once(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        ef.allow(mods, "vuln_engine", "2.0.60")
        ef.check(mods, "vuln_engine", "2.0.60", installed="2.0.64")
        ef.record(mods, "vuln_engine", "2.0.60")
        entry = ef.load(mods)["vuln_engine"]
        assert entry["highest"] == "2.0.60" and "allow" not in entry

    def test_allow_is_for_one_version_only(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        ef.allow(mods, "vuln_engine", "2.0.60")
        with pytest.raises(ef.EngineDowngradeError):
            ef.check(mods, "vuln_engine", "2.0.59")

    def test_allow_below_the_signed_minimum_is_refused(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64", minimum="2.0.62")
        with pytest.raises(ef.EngineDowngradeError, match="minimum"):
            ef.allow(mods, "vuln_engine", "2.0.61")

    def test_a_minimum_rising_after_allow_still_wins(self, mods):
        ef.record(mods, "vuln_engine", "2.0.64")
        ef.allow(mods, "vuln_engine", "2.0.60")
        ef.record(mods, "vuln_engine", "2.0.64", minimum="2.0.62")
        with pytest.raises(ef.EngineDowngradeError, match="minimum"):
            ef.check(mods, "vuln_engine", "2.0.60")


class TestFile:
    def test_corrupt_file_is_logged_not_fatal(self, mods, caplog):
        os.makedirs(os.path.dirname(ef._path(mods)), exist_ok=True)
        with open(ef._path(mods), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        assert ef.load(mods) == {}
        ef.record(mods, "vuln_engine", "1.0.0")  # rewrites it
        assert ef.load(mods)["vuln_engine"]["highest"] == "1.0.0"
        assert "Cannot read the engine version floor" in caplog.text

    def test_written_readable_by_the_server(self, mods):
        ef.record(mods, "vuln_engine", "1.0.0")
        assert os.stat(ef._path(mods)).st_mode & 0o777 == 0o640

    def test_a_symlink_in_place_of_the_file_is_never_followed(
        self, mods, tmp_path, caplog, monkeypatch
    ):
        monkeypatch.undo()  # the real _path, not engine_floor_guard's
        elsewhere = tmp_path / "elsewhere.json"
        elsewhere.write_text(json.dumps({"vuln_engine": {"highest": "0.0.1"}}))
        os.symlink(str(elsewhere), os.path.join(mods, ef.FLOOR_FILE))
        with pytest.raises(ef.FloorPathError):
            ef._path(mods)
        assert ef.load(mods) == {}  # logged, never read through the link
        ef.record(mods, "vuln_engine", "1.0.0")  # logged, never written there
        assert json.loads(elsewhere.read_text())["vuln_engine"]["highest"] == "0.0.1"
        assert "not inside" in caplog.text

    def test_path_is_resolved_inside_the_modules_directory(self, mods, monkeypatch):
        monkeypatch.undo()  # the real _path, not engine_floor_guard's
        dotted = os.path.join(mods, "sub", "..")
        assert ef._path(dotted) == os.path.join(os.path.realpath(mods), ef.FLOOR_FILE)

    def test_record_never_raises(self, mods, monkeypatch):
        def broken(*_args):
            raise OSError("read-only file system")

        monkeypatch.setattr(ef, "_save", broken)
        ef.record(mods, "vuln_engine", "1.0.0")  # logged only


class TestIdentity:
    def test_manifest_identity(self, tmp_path):
        (tmp_path / MANIFEST_NAME).write_text(
            json.dumps({"version": "1.2.3", "minimum_version": "1.2.0"})
        )
        assert ef.manifest_identity(str(tmp_path)) == ("1.2.3", "1.2.0")

    def test_manifest_identity_missing(self, tmp_path):
        assert ef.manifest_identity(str(tmp_path)) == (None, None)

    def test_plugin_identity(self, tmp_path):
        envelope = {"manifest": json.dumps({"version": "4.5.6"}), "sig": "x"}
        path = tmp_path / "p.js"
        path.write_bytes(
            b"code\n"
            + PLUGIN_SIG_PREFIX.encode()
            + base64.b64encode(json.dumps(envelope).encode())
        )
        assert ef.plugin_identity(str(path)) == ("4.5.6", None)

    def test_plugin_identity_unsigned(self, tmp_path):
        path = tmp_path / "p.js"
        path.write_bytes(b"code")
        assert ef.plugin_identity(str(path)) == (None, None)


class TestCli:
    def test_show_and_allow(self, mods, capsys):
        ef.record(mods, "vuln_engine", "2.0.64")
        assert ef._main(["--modules-path", mods, "allow", "vuln_engine", "2.0.1"]) == 0
        assert ef._main(["--modules-path", mods, "show"]) == 0
        assert '"allow": "2.0.1"' in capsys.readouterr().out

    def test_allow_below_minimum_exits_nonzero(self, mods, capsys):
        ef.record(mods, "vuln_engine", "2.0.64", minimum="2.0.64")
        assert ef._main(["--modules-path", mods, "allow", "vuln_engine", "2.0.1"]) == 1
        assert "refused" in capsys.readouterr().err

    def test_a_missing_modules_directory_is_refused(self, tmp_path, capsys):
        missing = str(tmp_path / "nowhere")
        assert ef._main(["--modules-path", missing, "show"]) == 2
        assert "not a modules directory" in capsys.readouterr().err
        assert not os.path.exists(missing)
