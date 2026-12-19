# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/check_server_wheels.py: pip's command line holds nothing from the
environment; the download folder is under ~/.cache even where RUNNER_TEMP is
set (2026-12-18)."""

import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "check_server_wheels", ROOT / "scripts" / "check_server_wheels.py"
)
wheels = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wheels)


def test_the_download_folder_ignores_runner_temp(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNNER_TEMP", "/elsewhere")
    monkeypatch.setenv("HOME", str(tmp_path))
    requirements = tmp_path / "req.txt"
    requirements.write_text("idna>=3\n", encoding="utf-8")
    seen = []

    def run(cmd, **_kwargs):
        seen.append(cmd)
        Path(cmd[cmd.index("--dest") + 1]).mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with patch.object(wheels.subprocess, "run", side_effect=run):
        assert wheels.main(["--requirements", str(requirements)]) == 0
    dests = {cmd[cmd.index("--dest") + 1] for cmd in seen}
    assert dests and all(d.startswith(str(tmp_path / ".cache")) for d in dests)
    assert not any("/elsewhere" in part for cmd in seen for part in cmd)
    assert not list((tmp_path / ".cache").glob("server-wheels-*"))
