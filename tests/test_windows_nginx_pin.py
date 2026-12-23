# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Windows nginx archive is pinned by SHA-256 AND SHA-512 (ROADMAP 28.28).

install-nginx.ps1 and the air-gap bundler must carry the same version and
both digests, and both must check both (scripts/render_nginx_configs.py
check_windows_nginx_pin runs in `make lint` through check-nginx-configs).
"""

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
INSTALLER = REPO / "installer" / "windows" / "install-nginx.ps1"
BUNDLER = REPO / "scripts" / "buildAirGapBundle.sh"


def _render():
    spec = importlib.util.spec_from_file_location(
        "render_nginx_configs", REPO / "scripts" / "render_nginx_configs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_pins_agree():
    assert not _render().check_windows_nginx_pin()


def test_a_sha512_drift_is_reported(tmp_path, monkeypatch):
    render = _render()
    text = INSTALLER.read_text(encoding="utf-8")
    drifted = re.sub(
        r'(\$NginxSha512\s*=\s*")[0-9a-f]{128}"', r"\g<1>" + "0" * 128 + '"', text
    )
    assert drifted != text
    copy = tmp_path / "install-nginx.ps1"
    copy.write_text(drifted, encoding="utf-8")
    monkeypatch.setattr(render, "WIN_INSTALLER", copy)
    problems = render.check_windows_nginx_pin()
    assert any("SHA512 differs" in p for p in problems), problems


def test_both_scripts_check_both_digests():
    installer = INSTALLER.read_text(encoding="utf-8")
    assert '@("SHA256", $NginxSha256), @("SHA512", $NginxSha512)' in installer
    assert "Get-FileHash -Path $zip -Algorithm $pin[0]" in installer
    bundler = BUNDLER.read_text(encoding="utf-8")
    assert 'sha512sum "$zip"' in bundler
    assert '"$got512" != "$NGINX_WIN_SHA512"' in bundler
