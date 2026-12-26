# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Release files the air-gap builder takes from GitHub (scripts/
buildAirGapBundle.sh): every published sidecar checked (.sha512 since
ROADMAP 28.28, the transition's .sha256), and the release's ML-DSA-87 signed
checksum list (28.18) refused when its signature is bad.  No network: curl
is a shell function serving local files; keys are made here."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"
SIGNER = REPO / "scripts" / "release-pq-sign.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="needs bash and jq, as the builder does",
)


def _func(name: str) -> str:
    text = BUILDER.read_text(encoding="utf-8")
    start = text.index(f"{name}() {{")
    return text[start : text.index("\n}\n", start) + 3]


def _release(tmp_path, files: dict) -> str:
    serve = tmp_path / "serve"
    serve.mkdir(exist_ok=True)
    assets = []
    for name, data in files.items():
        (serve / name).write_bytes(data)
        assets.append({"name": name, "browser_download_url": f"https://x/{name}"})
    return json.dumps({"assets": assets})


def _run(tmp_path, release_json: str, call: str, script_dir: Path):
    prelude = f"""
set -uo pipefail
SCRIPT_DIR={script_dir}
SERVE={tmp_path / "serve"}
warn() {{ echo "WARN: $*" >&2; }}
curl() {{
  local out="" url=""
  while [ $# -gt 0 ]; do
    case "$1" in -o) out="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac
  done
  local f="$SERVE/${{url##*/}}"
  [ -f "$f" ] || return 22
  if [ -n "$out" ]; then cp "$f" "$out"; else cat "$f"; fi
}}
"""
    funcs = "\n".join(
        _func(n)
        for n in (
            "_release_asset_url",
            "_release_asset_digests_match",
            "_release_pq_ok",
        )
    )
    (tmp_path / "release.json").write_text(release_json)
    script = (
        prelude + funcs + f'\nRELEASE="$(cat {tmp_path / "release.json"})"\n' + call
    )
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False
    )


def _sum(data: bytes, bits: int, name: str) -> bytes:
    return f"{hashlib.new(f'sha{bits}', data).hexdigest()}  {name}\n".encode()


def test_both_sidecars_must_match(tmp_path):
    data = b"package bytes"
    rel = _release(
        tmp_path,
        {
            "p.deb": data,
            "p.deb.sha512": _sum(data, 512, "p.deb"),
            "p.deb.sha256": _sum(data, 256, "p.deb"),
        },
    )
    local = tmp_path / "p.deb"
    local.write_bytes(data)
    ok = _run(
        tmp_path,
        rel,
        f'_release_asset_digests_match "$RELEASE" {local} p.deb',
        BUILDER.parent,
    )
    assert ok.returncode == 0, ok.stderr


@pytest.mark.parametrize("bad", ["sha512", "sha256"])
def test_a_mismatching_sidecar_leaves_the_file_out(tmp_path, bad):
    data = b"package bytes"
    files = {
        "p.deb": data,
        "p.deb.sha512": _sum(data, 512, "p.deb"),
        "p.deb.sha256": _sum(data, 256, "p.deb"),
    }
    files[f"p.deb.{bad}"] = _sum(b"other", int(bad[3:]), "p.deb")
    rel = _release(tmp_path, files)
    local = tmp_path / "p.deb"
    local.write_bytes(data)
    res = _run(
        tmp_path,
        rel,
        f'_release_asset_digests_match "$RELEASE" {local} p.deb',
        BUILDER.parent,
    )
    assert res.returncode == 1 and f".{bad}" in res.stderr


def test_sha512_alone_is_checked(tmp_path):
    data = b"package bytes"
    rel = _release(tmp_path, {"p.deb": data, "p.deb.sha512": _sum(b"x", 512, "p.deb")})
    local = tmp_path / "p.deb"
    local.write_bytes(data)
    res = _run(
        tmp_path,
        rel,
        f'_release_asset_digests_match "$RELEASE" {local} p.deb',
        BUILDER.parent,
    )
    assert res.returncode == 1


def _openssl_mldsa():
    if shutil.which("openssl") is None:
        return False
    out = subprocess.run(
        ["openssl", "list", "-signature-algorithms"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return "ML-DSA-87" in out.upper()


@pytest.mark.skipif(not _openssl_mldsa(), reason="needs OpenSSL 3.5+")
def test_signed_checksum_list_bad_signature_refuses_the_release(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # The copy in bin_dir has no pinned key beside it: the repository pins
    # the real release key (2026-12-26), so the real script would refuse to
    # sign with the throwaway key made here.
    signer = bin_dir / "release-pq-sign.sh"
    shutil.copy(SIGNER, signer)
    keys = tmp_path / "keys"
    subprocess.run(
        ["bash", str(signer), "keygen", str(keys)], check=True, capture_output=True
    )
    sums = tmp_path / "SHA512SUMS.txt"
    sums.write_bytes(_sum(b"a", 512, "a.deb"))
    env = {
        "RELEASE_PQ_SIGNING_KEY": (keys / "release-pq-signing-key.pem").read_text(),
        "PATH": "/usr/bin:/bin",
    }
    subprocess.run(
        ["bash", str(signer), "sign", str(sums)],
        check=True,
        capture_output=True,
        env=env,
    )
    good = {
        "SHA512SUMS.txt": sums.read_bytes(),
        "SHA512SUMS.txt.pq.sig": (tmp_path / "SHA512SUMS.txt.pq.sig").read_bytes(),
    }

    # No key pinned beside the signer yet: not judged (the window).
    rel = _release(tmp_path, {**good, "SHA512SUMS.txt": b"tampered\n"})
    assert _run(tmp_path, rel, '_release_pq_ok "$RELEASE"', bin_dir).returncode == 0

    shutil.copy(
        keys / "release-pq-public-key.pem", bin_dir / "release-pq-public-key.pem"
    )
    rel = _release(tmp_path, good)
    assert _run(tmp_path, rel, '_release_pq_ok "$RELEASE"', bin_dir).returncode == 0
    rel = _release(tmp_path, {**good, "SHA512SUMS.txt": b"tampered\n"})
    assert _run(tmp_path, rel, '_release_pq_ok "$RELEASE"', bin_dir).returncode == 1
    # An older release with no signed list: accepted on its sidecars.
    rel = _release(tmp_path, {"p.deb": b"x"})
    assert _run(tmp_path, rel, '_release_pq_ok "$RELEASE"', bin_dir).returncode == 0
