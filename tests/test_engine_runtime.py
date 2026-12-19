# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Per-build runtime copies of Pro+ engines (engine_runtime).

An engine is imported from ``<modules>/.runtime/<code>/<version>-<digest>/``,
never from the live directory the installer writes: a re-import from the same
path returns the library the process already maps, a distinct path loads the
new build (proven on 3.11 and 3.14, 2026-12-19).
"""

import json
import os
import time
from unittest.mock import patch

import pytest

from backend.licensing import engine_runtime


def _bundle(root, code="rt_engine", version="1.0.0", manifest=b"m1", so=b"so1"):
    live = os.path.join(str(root), f"{code}_3.x")
    os.makedirs(live, exist_ok=True)
    with open(os.path.join(live, f"{code}.abi3.so"), "wb") as fh:
        fh.write(so)
    with open(os.path.join(live, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump({"version": version}, fh)
    with open(os.path.join(live, "MANIFEST.json"), "wb") as fh:
        fh.write(manifest)
    return live, os.path.join(live, f"{code}.abi3.so")


class TestPrepareCopy:
    def test_copy_lands_in_a_per_build_directory(self, tmp_path):
        live, so = _bundle(tmp_path)
        copy = engine_runtime.prepare_copy("rt_engine", so)
        digest = engine_runtime.fingerprint(live)
        assert copy == os.path.join(
            str(tmp_path),
            ".runtime",
            "rt_engine",
            f"1.0.0-{digest}",
            "rt_engine.abi3.so",
        )
        with open(copy, "rb") as fh:
            assert fh.read() == b"so1"

    def test_copy_is_a_real_copy_not_a_hardlink(self, tmp_path):
        _, so = _bundle(tmp_path)
        copy = engine_runtime.prepare_copy("rt_engine", so)
        assert os.stat(copy).st_ino != os.stat(so).st_ino

    def test_new_manifest_gets_a_new_directory(self, tmp_path):
        _, so = _bundle(tmp_path)
        first = engine_runtime.prepare_copy("rt_engine", so)
        _bundle(tmp_path, version="1.0.1", manifest=b"m2", so=b"so2")
        second = engine_runtime.prepare_copy("rt_engine", so)
        assert os.path.dirname(first) != os.path.dirname(second)
        with open(first, "rb") as fh:
            assert fh.read() == b"so1"  # the old build's copy is untouched

    def test_lost_race_uses_the_existing_copy(self, tmp_path):
        _, so = _bundle(tmp_path)
        first = engine_runtime.prepare_copy("rt_engine", so)
        again = engine_runtime.prepare_copy("rt_engine", so)
        assert first == again
        leftovers = [
            n
            for n in os.listdir(os.path.dirname(os.path.dirname(first)))
            if n.startswith(".tmp-")
        ]
        assert leftovers == []

    def test_marks_the_copy_with_this_pid(self, tmp_path):
        _, so = _bundle(tmp_path)
        copy_dir = os.path.dirname(engine_runtime.prepare_copy("rt_engine", so))
        assert os.path.exists(f"{copy_dir}.pid-{os.getpid()}")

    def test_no_manifest_is_refused(self, tmp_path):
        live, so = _bundle(tmp_path)
        os.remove(os.path.join(live, "MANIFEST.json"))
        with pytest.raises(ValueError):
            engine_runtime.prepare_copy("rt_engine", so)


class TestCleanup:
    def _age(self, path, seconds):
        old = time.time() - seconds
        os.utime(path, (old, old))

    def test_keeps_a_copy_a_live_process_marked(self, tmp_path):
        live, so = _bundle(tmp_path)
        copy_dir = os.path.dirname(engine_runtime.prepare_copy("rt_engine", so))
        self._age(copy_dir, 3600)
        assert engine_runtime.cleanup("rt_engine", live) == []
        assert os.path.isdir(copy_dir)

    def test_removes_an_old_copy_only_dead_pids_marked(self, tmp_path):
        live, so = _bundle(tmp_path)
        copy_dir = os.path.dirname(engine_runtime.prepare_copy("rt_engine", so))
        os.rename(f"{copy_dir}.pid-{os.getpid()}", f"{copy_dir}.pid-999999999")
        self._age(copy_dir, 3600)
        with patch.object(engine_runtime, "_pid_alive", return_value=False):
            removed = engine_runtime.cleanup("rt_engine", live)
        assert removed == [os.path.basename(copy_dir)]
        assert not os.path.exists(copy_dir)
        assert not os.path.exists(f"{copy_dir}.pid-999999999")

    def test_never_removes_a_young_copy(self, tmp_path):
        live, so = _bundle(tmp_path)
        copy_dir = os.path.dirname(engine_runtime.prepare_copy("rt_engine", so))
        os.remove(f"{copy_dir}.pid-{os.getpid()}")
        assert engine_runtime.cleanup("rt_engine", live) == []
        assert os.path.isdir(copy_dir)

    def test_nothing_to_clean(self, tmp_path):
        live, _ = _bundle(tmp_path)
        assert engine_runtime.cleanup("rt_engine", live) == []


class TestStampsAndMemory:
    def test_dir_stamp_changes_when_any_file_changes(self, tmp_path):
        live, _ = _bundle(tmp_path)
        before = engine_runtime.dir_stamp(live)
        with open(os.path.join(live, "MANIFEST.json.sig"), "wb") as fh:
            fh.write(b"sig")
        assert engine_runtime.dir_stamp(live) != before

    def test_dir_stamp_of_a_missing_dir(self, tmp_path):
        assert engine_runtime.dir_stamp(str(tmp_path / "nope")) == ""

    def test_read_version(self, tmp_path):
        live, _ = _bundle(tmp_path, version="2.3.4")
        assert engine_runtime.read_version(live) == "2.3.4"
        assert engine_runtime.read_version(str(tmp_path)) is None

    @pytest.mark.skipif(not os.path.exists("/proc/self/smaps"), reason="Linux only")
    def test_mapped_rss_of_a_loaded_library(self):
        import _ssl  # pylint: disable=import-outside-toplevel

        assert engine_runtime.mapped_rss_kb(_ssl.__file__) > 0

    def test_mapped_rss_of_an_unmapped_path(self, tmp_path):
        assert engine_runtime.mapped_rss_kb(str(tmp_path / "x.so")) in (0, None)

    def test_current_rss(self):
        assert engine_runtime.current_rss_kb() > 0
