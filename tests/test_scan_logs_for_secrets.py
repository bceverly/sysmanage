# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/scan_logs_for_secrets.py (ROADMAP 28.5): what it finds, what it
lets pass, and that its report never repeats a secret."""

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scan_logs_for_secrets.py"

JWT = (
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
    "eyJ1c2VyX2lkIjoib3BzQGV4YW1wbGUuY29tIn0."
    "c2lnbmF0dXJlLXNpZ25hdHVyZS1zaWduYXR1cmU"
)


@pytest.fixture(scope="module", name="scan")
def _scan():
    spec = importlib.util.spec_from_file_location("scan_logs_for_secrets", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _kinds(scan, line):
    return [kind for kind, _ in scan.scan_line(line, list(scan.SEEDS))]


# The fake secrets are split into pieces so the repo's own secret scanners do
# not flag this file; the scanner under test sees the joined line.
@pytest.mark.parametrize(
    "line,kind",
    [
        ("login ok token " + JWT, "signed token (JWT)"),
        (
            "header Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123",
            "bearer credential",
        ),
        ("key smk_ABCDEFGHIJKLMNOPQRSTUVWXYZ012345", "SysManage API key"),
        ("vault hvs.CAESIJ1abcdefghijklmnopqrstuvwx", "OpenBAO token"),
        ("aws AKIA" + "ABCDEFGHIJKLMNOP", "AWS access key"),
        (
            "-----BEGIN OPENSSH " + "PRIVATE KEY-----b3BlbnNzaC1rZXktdjEAAAAA",
            "private key",
        ),
        (
            "hash $argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2g",
            "password hash",
        ),
        ("connect password=Sup3rS3cret! host=db", "secret-named pair"),
        ('{"client_secret": "abcdef123456"}', "secret-named pair"),
        ("jwt test_jwt_secret_key_for_testing_purposes_32bytes", "seeded test secret"),
    ],
)
def test_it_finds(scan, line, kind):
    assert kind in _kinds(scan, line)


@pytest.mark.parametrize(
    "line",
    [
        "password=[REDACTED] user=ops",
        "api_key=*** set",
        "has_password=True",
        "token_expires=3600",
        "password: <MagicMock name='x' id='1'>",
        "secret_ref=ref-0123456789abcdef",
        "        nvd_api_key=settings_update.nvd_api_key,",
        "RuntimeError: password=hunter2 at db.internal:5432",
        "Expired token.",
    ],
)
def test_it_lets_pass(scan, line):
    assert not _kinds(scan, line)


def test_the_report_never_repeats_a_secret(scan, tmp_path, capsys):
    secret = "Sup3rS3cret-value-xyz"
    (tmp_path / "app.log").write_text(f"x\npassword={secret}\n{JWT}\n")
    assert scan.main([str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert secret not in out and JWT not in out
    assert "app.log:2: secret-named pair" in out
    assert "app.log:3: signed token (JWT)" in out


def test_clean_logs_pass_and_missing_logs_say_so(scan, tmp_path, capsys):
    (tmp_path / "app.log").write_text("all quiet\n")
    assert scan.main([str(tmp_path)]) == 0
    assert scan.main([str(tmp_path / "nothing-here")]) == 2
    assert "make scan-test-logs" in capsys.readouterr().err


def test_an_extra_seed(scan, tmp_path):
    (tmp_path / "a.log").write_text("value canary-extra-123 here\n")
    assert scan.main([str(tmp_path), "--seed", "canary-extra-123"]) == 1
