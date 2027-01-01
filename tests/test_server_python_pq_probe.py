# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""scripts/server_python_pq_probe.py reads the negotiated TLS group off the
wire, and server-python-linux.yml proves the pinned Python with it on both
Linux architectures (aarch64 on GitHub's ARM runner, ROADMAP 28.18)."""

import importlib.util
import shutil
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "server_python_pq_probe.py"
WORKFLOW = ROOT / ".github" / "workflows" / "server-python-linux.yml"


def _load():
    spec = importlib.util.spec_from_file_location("server_python_pq_probe", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


probe = _load()


def _server_hello(group: int, random: bytes = b"\x01" * 32, extra=b"") -> bytes:
    key_share = group.to_bytes(2, "big") + (4).to_bytes(2, "big") + b"\xaa" * 4
    exts = b"\x00\x2b\x00\x02\x03\x04"  # supported_versions: TLS 1.3
    exts += extra
    exts += b"\x00\x33" + len(key_share).to_bytes(2, "big") + key_share
    hello = b"\x03\x03" + random + b"\x20" + b"\x02" * 32 + b"\x13\x01" + b"\x00"
    hello += len(exts).to_bytes(2, "big") + exts
    handshake = b"\x02" + len(hello).to_bytes(3, "big") + hello
    return b"\x16\x03\x03" + len(handshake).to_bytes(2, "big") + handshake


@pytest.mark.parametrize(
    ("gid", "name"),
    [(0x11EC, "X25519MLKEM768"), (0x001D, "X25519"), (0x11ED, "SecP384r1MLKEM1024")],
)
def test_the_group_is_read_from_the_server_hello(gid, name):
    assert probe.server_hello_group(_server_hello(gid)) == name


def test_an_unknown_group_is_shown_by_number_and_other_extensions_are_skipped():
    extra = b"\x00\x10\x00\x03\x02h2"
    assert probe.server_hello_group(_server_hello(0x4242, extra=extra)) == "0x4242"


def test_a_hello_retry_request_is_not_the_answer():
    hrr = _server_hello(0x11EC, random=probe.HELLO_RETRY)
    assert probe.server_hello_group(hrr) is None
    assert probe.server_hello_group(hrr + _server_hello(0x001D)) == "X25519"


def test_records_that_are_not_a_server_hello_are_skipped():
    ccs = b"\x14\x03\x03\x00\x01\x01"
    assert probe.server_hello_group(ccs + _server_hello(0x11EC)) == "X25519MLKEM768"
    assert probe.server_hello_group(b"\x16\x03") is None


def _openssl_35() -> bool:
    return (
        ssl.OPENSSL_VERSION_INFO[:2] >= (3, 5) and "LibreSSL" not in ssl.OPENSSL_VERSION
    )


@pytest.fixture(name="cert")
def _cert(tmp_path):
    if not shutil.which("openssl"):
        pytest.skip("needs the openssl command for a test certificate")
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
        ]
        + [
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
        ]
        + ["-days", "1", "-keyout", str(key), "-out", str(crt)],
        check=True,
        capture_output=True,
    )
    return crt, key


@pytest.mark.skipif(not _openssl_35(), reason="needs a Python linked to OpenSSL 3.5+")
def test_two_openssl_35_ends_negotiate_x25519mlkem768(cert):
    crt, key = cert
    result = probe.probe(sys.executable, str(crt), str(key))
    assert result["group"] == "X25519MLKEM768"
    assert result["tls"] == "TLSv1.3"


@pytest.mark.skipif(
    not (_openssl_35() and sys.platform.startswith("linux")),
    reason="needs OpenSSL 3.5+ and a POSIX shell wrapper",
)
def test_a_classical_client_is_reported_as_classical(cert, tmp_path, monkeypatch):
    crt, key = cert
    conf = tmp_path / "classical.cnf"
    conf.write_text(
        "openssl_conf = init\n[init]\nssl_conf = ssl\n[ssl]\nsystem_default = d\n"
        "[d]\nGroups = X25519\n",
        encoding="utf-8",
    )
    server = tmp_path / "server-python"
    server.write_text(f'#!/bin/sh\nunset OPENSSL_CONF\nexec "{sys.executable}" "$@"\n')
    server.chmod(0o755)
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "--server-python", str(server)]
        + ["--cert", str(crt), "--key", str(key), "--expect", "X25519MLKEM768"],
        capture_output=True,
        text=True,
        env={"OPENSSL_CONF": str(conf), "PATH": "/usr/bin:/bin"},
        timeout=60,
        check=False,
    )
    assert out.returncode == 1
    assert '"group": "X25519"' in out.stdout


# ------------------------------------------------------------- the workflow


def test_the_pinned_python_is_proven_on_both_linux_architectures():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    job = wf["jobs"]["pinned-python"]
    runners = [leg["runner"] for leg in job["strategy"]["matrix"]["include"]]
    assert sorted(runners) == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    machines = {
        leg["runner"]: leg["machine"] for leg in job["strategy"]["matrix"]["include"]
    }
    assert machines["ubuntu-24.04-arm"] == "aarch64"
    runs = "\n".join(step.get("run", "") for step in job["steps"])
    assert "installer/python/install-python-linux.sh" in runs
    assert "scripts/server_python_pq_probe.py" in runs
    assert "--expect X25519MLKEM768" in runs
    paths = wf[True]["pull_request"]["paths"]  # PyYAML reads "on" as True
    assert "installer/python/install-python-linux.sh" in paths
