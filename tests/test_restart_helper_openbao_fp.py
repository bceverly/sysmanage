# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The root restart helper writes the SHA-256 of OpenBAO's init.json -- the
hash only -- for the server's unseal escrow warning (ROADMAP 28.5, Bryan
2026-12-22).  The server never reads the root-only file itself.

The helper runs as shipped except ``openbao_keyfile`` (a temporary init.json)
and ``mtls_platform`` (no nginx here).
"""

import hashlib
import os
import shutil
import subprocess  # nosec B404 - runs the repository's own helper script
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
HELPER = REPO / "installer" / "restart-helper" / "sysmanage-restart-helper.sh"

pytestmark = pytest.mark.skipif(
    sys.platform.startswith("win") or shutil.which("sh") is None,
    reason="the restart helper is a POSIX shell script",
)


def _replace(script: str, name: str, body: str) -> str:
    start = script.index(f"{name}() {{")
    end = script.index("\n}\n", start) + 3
    return script[:start] + body + script[end:]


@pytest.fixture
def helper(tmp_path):
    keyfile = tmp_path / "openbao" / "init.json"
    keyfile.parent.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    script = HELPER.read_text(encoding="utf-8")
    script = _replace(
        script, "openbao_keyfile", f'openbao_keyfile() {{\n\techo "{keyfile}"\n}}\n'
    )
    script = _replace(script, "mtls_platform", "mtls_platform() {\n\treturn 1\n}\n")
    path = tmp_path / "helper.sh"
    path.write_text(script, encoding="utf-8")

    def run():
        return subprocess.run(  # nosec B603 B607 - the test's own copy
            ["sh", str(path), str(state / "restart-request"), "nobody"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    return {
        "run": run,
        "keyfile": keyfile,
        "fp": state / "openbao-unseal.sha256",
        "ask": state / "openbao-fingerprint-request",
    }


def test_the_fingerprint_is_the_sha256_of_init_json(helper):
    helper["keyfile"].write_bytes(b'{"unseal_keys_b64": ["k"], "root_token": "t"}')
    helper["ask"].write_text("x", encoding="utf-8")
    result = helper["run"]()
    assert result.returncode == 0, result.stdout + result.stderr
    expected = hashlib.sha256(helper["keyfile"].read_bytes()).hexdigest()
    assert helper["fp"].read_text(encoding="ascii").strip() == expected
    assert oct(helper["fp"].stat().st_mode & 0o777) == "0o644"
    assert not helper["ask"].exists()  # the request is consumed


def test_a_rewritten_init_json_changes_the_fingerprint(helper):
    helper["keyfile"].write_bytes(b'{"root_token": "one"}')
    helper["run"]()
    first = helper["fp"].read_text(encoding="ascii")
    helper["keyfile"].write_bytes(b'{"root_token": "two"}')
    helper["run"]()
    assert helper["fp"].read_text(encoding="ascii") != first


def test_no_init_json_no_fingerprint(helper):
    helper["fp"].write_text("0" * 64 + "\n", encoding="ascii")  # a stale one
    assert helper["run"]().returncode == 0
    assert not helper["fp"].exists()


def test_a_planted_link_is_replaced_not_written_through(helper, tmp_path):
    helper["keyfile"].write_bytes(b"material")
    victim = tmp_path / "victim"
    victim.write_text("keep", encoding="utf-8")
    os.symlink(victim, helper["fp"])
    assert helper["run"]().returncode == 0
    assert victim.read_text(encoding="utf-8") == "keep"
    assert not helper["fp"].is_symlink()


def test_a_linked_init_json_is_not_hashed(helper, tmp_path):
    real = tmp_path / "elsewhere"
    real.write_bytes(b"material")
    os.symlink(real, helper["keyfile"])
    assert helper["run"]().returncode == 0
    assert not helper["fp"].exists()
