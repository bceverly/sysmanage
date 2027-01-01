# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What the air-gap builder (scripts/buildAirGapBundle.sh) trusts in a
release, ROADMAP 28.35 / 28.28 (2026-12-27):

* every file taken from a release with ML-DSA-87 signed checksum lists must
  be listed there (SHA512SUMS.txt and the late SHA512SUMS-<part>.txt), on
  the host and in the Linux containers (scripts/airgap_release_check.sh);
* RELEASE_TAG builds the media from a named release instead of "latest";
* an OpenBAO file with no pin (a custom OPENBAO_VERSION) is held to
  upstream's checksums-<os>.txt instead of passing unchecked;
* the cross-built stand-ins for the repository-less BSD processors, pkg(8)
  and sysmanage-nginx are picked by the builder's patterns from the names a
  real release publishes (server 3.16.1.49, agent 3.16.1.51).

No network: curl is a shell function (or a PATH stub) serving local files.
"""

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"
CHECKER = REPO / "scripts" / "airgap_release_check.sh"
SIGNER = REPO / "scripts" / "release-pq-sign.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None or shutil.which("jq") is None,
    reason="needs bash and jq, as the builder does",
)


def _func(name: str) -> str:
    text = BUILDER.read_text(encoding="utf-8")
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


CURL_FUNC = """
curl() {
  local out="" url=""
  while [ $# -gt 0 ]; do
    case "$1" in -o) out="$2"; shift 2 ;; -*) shift ;; *) url="$1"; shift ;; esac
  done
  local f="$SERVE/${url##*/}"
  [ -f "$f" ] || return 22
  if [ -n "$out" ]; then cp "$f" "$out"; else cat "$f"; fi
}
"""


def _serve(tmp_path, files: dict) -> str:
    serve = tmp_path / "serve"
    serve.mkdir(exist_ok=True)
    assets = []
    for name, data in files.items():
        (serve / name).write_bytes(data)
        assets.append({"name": name, "browser_download_url": f"https://x/{name}"})
    return json.dumps({"tag_name": "v9.9.9.9", "assets": assets})


def _bash(tmp_path, script: str, funcs=(), script_dir: Path = BUILDER.parent):
    cache = tmp_path / "cache"
    cache.mkdir(exist_ok=True)
    prelude = (
        "set -uo pipefail\n"
        f"SCRIPT_DIR={script_dir}\nSERVE={tmp_path / 'serve'}\n"
        f"GH_API_CACHE={cache}\n_OPENBAO_VERSION=9.9.9\n"
        'warn() { echo "WARN: $*" >&2; }\n' + CURL_FUNC
    )
    body = prelude + "\n".join(_func(n) for n in funcs) + "\n" + script
    return subprocess.run(
        ["bash", "-c", body], capture_output=True, text=True, check=False
    )


def _line(data: bytes, name: str, bits: int = 512) -> bytes:
    return f"{hashlib.new(f'sha{bits}', data).hexdigest()}  {name}\n".encode()


DIGEST_FUNCS = (
    "_release_asset_url",
    "_release_signed_list",
    "_release_asset_digests_match",
)


def _digest_check(tmp_path, signed: bytes, local: bytes, extra=None):
    rel = _serve(tmp_path, {"p.deb": local, **(extra or {})})
    (tmp_path / "rel.json").write_text(rel)
    (tmp_path / "cache" / "signed-sha512-v9.9.9.9.txt").parent.mkdir(exist_ok=True)
    (tmp_path / "cache" / "signed-sha512-v9.9.9.9.txt").write_bytes(signed)
    f = tmp_path / "p.deb"
    f.write_bytes(local)
    return _bash(
        tmp_path,
        f'R="$(cat {tmp_path / "rel.json"})"\n_release_asset_digests_match "$R" {f} p.deb',
        DIGEST_FUNCS,
    )


def test_a_file_in_the_signed_list_is_taken(tmp_path):
    res = _digest_check(tmp_path, _line(b"pkg", "p.deb"), b"pkg")
    assert res.returncode == 0, res.stderr


def test_a_file_missing_from_the_signed_list_is_left_out(tmp_path):
    res = _digest_check(tmp_path, _line(b"pkg", "other.deb"), b"pkg")
    assert res.returncode == 1 and "not in the release's signed" in res.stderr


def test_matching_sidecars_do_not_save_a_file_the_signed_list_contradicts(tmp_path):
    """A replaced asset with replaced sidecars: only the signed list knows."""
    res = _digest_check(
        tmp_path,
        _line(b"original", "p.deb"),
        b"replaced",
        extra={"p.deb.sha512": _line(b"replaced", "p.deb")},
    )
    assert res.returncode == 1 and "signed checksum list" in res.stderr


def test_without_a_signed_list_the_sidecars_decide(tmp_path):
    res = _digest_check(
        tmp_path, b"", b"pkg", extra={"p.deb.sha512": _line(b"pkg", "p.deb")}
    )
    assert res.returncode == 0, res.stderr


def _openssl_mldsa() -> bool:
    if shutil.which("openssl") is None:
        return False
    out = subprocess.run(
        ["openssl", "list", "-signature-algorithms"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return "ML-DSA-87" in out.upper()


def _signed(tmp_path, signer, keys, name: str, content: bytes) -> dict:
    sums = tmp_path / name
    sums.write_bytes(content)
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
    return {name: content, f"{name}.pq.sig": (tmp_path / f"{name}.pq.sig").read_bytes()}


@pytest.mark.skipif(not _openssl_mldsa(), reason="needs OpenSSL 3.5+")
def test_every_signed_list_is_verified_and_kept(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    signer = bin_dir / "release-pq-sign.sh"
    shutil.copy(SIGNER, signer)
    keys = tmp_path / "keys"
    subprocess.run(
        ["bash", str(signer), "keygen", str(keys)], check=True, capture_output=True
    )
    main = _signed(tmp_path, signer, keys, "SHA512SUMS.txt", _line(b"a", "a.deb"))
    late = _signed(tmp_path, signer, keys, "SHA512SUMS-macos.txt", _line(b"m", "m.pkg"))
    shutil.copy(keys / "release-pq-public-key.pem", bin_dir)
    funcs = ("_release_asset_url", "_release_signed_list", "_release_pq_ok")
    kept = tmp_path / "cache" / "signed-sha512-v9.9.9.9.txt"

    (tmp_path / "rel.json").write_text(_serve(tmp_path, {**main, **late}))
    res = _bash(
        tmp_path,
        f'_release_pq_ok "$(cat {tmp_path / "rel.json"})"',
        funcs,
        bin_dir,
    )
    assert res.returncode == 0, res.stderr
    assert kept.read_bytes() == _line(b"a", "a.deb") + _line(b"m", "m.pkg")

    kept.unlink()
    (tmp_path / "rel.json").write_text(
        _serve(tmp_path, {**main, **late, "SHA512SUMS-macos.txt": b"tampered\n"})
    )
    res = _bash(
        tmp_path,
        f'_release_pq_ok "$(cat {tmp_path / "rel.json"})"',
        funcs,
        bin_dir,
    )
    assert res.returncode == 1 and not kept.exists()


# --- the containers' check --------------------------------------------------


def _checker(tmp_path, files: dict, signed: bytes, local: bytes):
    rel = _serve(tmp_path, files)
    (tmp_path / "rel.json").write_text(rel)
    (tmp_path / "signed.txt").write_bytes(signed)
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    (stub / "curl").write_text(
        "#!/bin/bash\n" + CURL_FUNC.replace("curl()", "c()") + 'c "$@"\n'
    )
    (stub / "curl").chmod(0o755)
    target = tmp_path / "pkg.rpm"
    target.write_bytes(local)
    env = {
        "PATH": f"{stub}:/usr/bin:/bin",
        "SERVE": str(tmp_path / "serve"),
        "RELEASE_SHA512SUMS": str(tmp_path / "signed.txt"),
        "RELEASE_JSON_FILE": str(tmp_path / "rel.json"),
    }
    res = subprocess.run(
        ["sh", str(CHECKER), str(target), "https://x/pkg.rpm"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return res, target


def test_container_check_accepts_a_listed_file(tmp_path):
    res, target = _checker(
        tmp_path,
        {"pkg.rpm.sha512": _line(b"rpm", "pkg.rpm")},
        _line(b"rpm", "pkg.rpm"),
        b"rpm",
    )
    assert res.returncode == 0 and target.exists(), res.stderr


def test_container_check_refuses_and_deletes_an_unlisted_file(tmp_path):
    res, target = _checker(tmp_path, {}, _line(b"rpm", "x.rpm"), b"rpm")
    assert res.returncode == 1 and not target.exists()


def test_container_check_refuses_a_bad_sidecar(tmp_path):
    res, target = _checker(
        tmp_path, {"pkg.rpm.sha256": _line(b"no", "pkg.rpm", 256)}, b"", b"rpm"
    )
    assert res.returncode == 1 and ".sha256" in res.stderr and not target.exists()


def test_container_check_warns_when_nothing_is_published(tmp_path):
    res, target = _checker(tmp_path, {}, b"", b"rpm")
    assert res.returncode == 0 and "not checked" in res.stderr and target.exists()


def test_every_container_release_download_is_checked():
    lines = BUILDER.read_text(encoding="utf-8").splitlines()
    downloads = [
        i
        for i, line in enumerate(lines)
        if re.search(r'curl -fsSL -o \S+ "\$(ASSET_URL|PYURL)"', line)
    ]
    assert len(downloads) >= 8
    for i in downloads:
        assert "airgap_release_check.sh" in lines[i + 1], lines[i]
    text = "\n".join(lines)
    assert text.count('"${RELEASE_CHECK_MOUNTS[@]}"') == text.count(
        '-v "$RELEASE_JSON:/release.json:ro"'
    )


# --- RELEASE_TAG ------------------------------------------------------------


@pytest.mark.parametrize(
    "tag,want",
    [
        ("", "/releases/latest"),
        ("v3.16.1.49", "/releases/tags/v3.16.1.49"),
        ("3.16.1.49", "/releases/tags/v3.16.1.49"),
    ],
)
def test_release_tag_picks_the_release(tmp_path, tag, want):
    res = _bash(
        tmp_path,
        f'PRODUCT=server RELEASE_TAG="{tag}" _release_api_url',
        ("_gh_owner_repo", "_release_api_url"),
    )
    assert (
        res.stdout.strip() == f"https://api.github.com/repos/bceverly/sysmanage{want}"
    )


def test_a_malformed_release_tag_is_refused():
    text = BUILDER.read_text(encoding="utf-8")
    assert 'RELEASE_TAG" =~ ^v?[0-9]+([.][0-9]+){1,3}$' in text
    assert "_release_api_url" in text[: text.index("\n_manifest() {")]
    assert '/releases/latest" > "$RELEASE_JSON"' not in text


# --- OpenBAO without pins ---------------------------------------------------


@pytest.mark.parametrize(
    "listed,local,ok",
    [("bao", "bao", True), ("bao", "other", False), (None, "bao", False)],
)
def test_unpinned_openbao_is_held_to_upstream_checksums(tmp_path, listed, local, ok):
    name = "bao_9.9.9_Linux_x86_64.tar.gz"
    files = {}
    if listed:
        files["checksums-linux.txt"] = _line(listed.encode(), name, 256)
    _serve(tmp_path, files)
    f = tmp_path / name
    f.write_bytes(local.encode())
    res = _bash(
        tmp_path,
        f"_bao_upstream_check https://x/{name} {f} {name}",
        ("_bao_upstream_check",),
    )
    assert (res.returncode == 0) is ok, res.stderr


def test_bao_download_never_passes_an_unpinned_file_unchecked():
    body = _func("_bao_download")
    assert "not checked" not in body and "_bao_upstream_check" in body


# --- the names a real release publishes -------------------------------------

SERVER_3_16_1_49 = """
pkg-2.9.4_freebsd14_powerpc64le.pkg pkg-2.9.4_freebsd14_riscv64.pkg
pkg-2.9.4_freebsd15_powerpc64le.pkg pkg-2.9.4_freebsd15_riscv64.pkg
sysmanage-3.16.1.49-freebsd14-aarch64.pkg sysmanage-3.16.1.49-freebsd14-powerpc64le.pkg
sysmanage-3.16.1.49-freebsd14-riscv64.pkg sysmanage-3.16.1.49-freebsd14.pkg
sysmanage-3.16.1.49-freebsd15-aarch64.pkg sysmanage-3.16.1.49-freebsd15-powerpc64le.pkg
sysmanage-3.16.1.49-freebsd15-riscv64.pkg sysmanage-3.16.1.49-freebsd15.pkg
sysmanage-3.16.1.49-netbsd.tgz sysmanage-3.16.1.49-netbsd10-aarch64.tgz
sysmanage-3.16.1.49-netbsd11-aarch64.tgz sysmanage-3.16.1.49-netbsd11-riscv64.tgz
sysmanage-3.16.1.49-netbsd11.tgz sysmanage-3.16.1.49-openbsd.tar.gz
sysmanage-3.16.1.49-openbsd79-arm64.tgz sysmanage-3.16.1.49-openbsd79-riscv64.tgz
sysmanage-3.16.1.49-openbsd79.tgz sysmanage-3.16.1.49-openbsd80-arm64.tgz
sysmanage-3.16.1.49-openbsd80-riscv64.tgz sysmanage-3.16.1.49-openbsd80.tgz
sysmanage-nginx-3.16.1.49-freebsd-powerpc64le.pkg sysmanage-nginx-3.16.1.49-freebsd-riscv64.pkg
sysmanage-nginx-3.16.1.49-netbsd.tgz sysmanage-nginx-3.16.1.49-netbsd11-riscv64.tgz
sysmanage-nginx-3.16.1.49-openbsd79.tgz sysmanage-nginx-3.16.1.49-openbsd80.tgz
sysmanage-nginx-3.16.1.49.pkg sysmanage-openbsd-port-3.16.1.49.tar.gz
sysmanage-postgresql18-server-18.7-freebsd-powerpc64le.pkg
sysmanage-postgresql18-server-18.7-freebsd-riscv64.pkg
sysmanage-postgresql18-server-18.7-netbsd11-riscv64.tgz
sysmanage-server-python-freebsd14-riscv64.tar.gz sysmanage-3.16.1.49-macos.pkg
""".split()

AGENT_3_16_1_51 = """
pkg-2.9.4_freebsd14_powerpc64le.pkg pkg-2.9.4_freebsd14_riscv64.pkg
pkg-2.9.4_freebsd15_powerpc64le.pkg pkg-2.9.4_freebsd15_riscv64.pkg
sysmanage-agent-3.16.1.51-freebsd14-aarch64.pkg sysmanage-agent-3.16.1.51-freebsd14-powerpc64le.pkg
sysmanage-agent-3.16.1.51-freebsd14-riscv64.pkg sysmanage-agent-3.16.1.51-freebsd14.pkg
sysmanage-agent-3.16.1.51-freebsd15-aarch64.pkg sysmanage-agent-3.16.1.51-freebsd15-powerpc64le.pkg
sysmanage-agent-3.16.1.51-freebsd15-riscv64.pkg sysmanage-agent-3.16.1.51-freebsd15.pkg
sysmanage-agent-3.16.1.51-netbsd10-aarch64.tgz sysmanage-agent-3.16.1.51-netbsd11-aarch64.tgz
sysmanage-agent-3.16.1.51-netbsd11-riscv64.tgz sysmanage-agent-3.16.1.51-netbsd11.tgz
sysmanage-agent-3.16.1.51.tgz sysmanage-agent-3.16.1.51-openbsd-port.tar.gz
sysmanage-agent-3.16.1.51-openbsd79-riscv64.tgz sysmanage-agent-3.16.1.51-openbsd80.tgz
sysmanage-python-netbsd11-riscv64.tar.gz sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz
""".split()


def _patterns(product: str, pkg: str) -> dict:
    """The builder's own patterns for one product, as its functions print them."""
    funcs = "\n".join(
        _func(n)
        for n in (
            "_cross_pattern",
            "_nginx_pattern",
            "build_freebsd",
            "build_netbsd",
            "build_openbsd",
        )
    )
    script = (
        f"PRODUCT={product}\nPKG_NAME={pkg}\n"
        '_build_bsd() { printf "%s\\n" "$2"; }\n' + funcs + "\n"
        "for os in freebsd netbsd openbsd; do\n"
        '  printf "%s\\t%s\\t%s\\t%s\\n" "$os" "$(build_$os)" '
        '"$(_cross_pattern $os)" "$(_nginx_pattern $os)"\n'
        "done\n"
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout
    rows = {}
    for line in out.splitlines():
        os_name, packages, cross, nginx = line.split("\t")
        rows[os_name] = {"packages": packages, "cross": cross, "nginx": nginx}
    return rows


def _picked(pattern: str, names, exclude: str = "") -> set:
    if not pattern:
        return set()
    return {
        n
        for n in names
        if re.search(pattern, n) and not (exclude and re.search(exclude, n))
    }


def test_server_media_take_the_stand_ins_pkg_and_nginx_of_a_real_release():
    rows = _patterns("server", "sysmanage")
    names = SERVER_3_16_1_49
    # _build_bsd excludes macOS files and sysmanage-nginx from packages/.
    fb = _picked(rows["freebsd"]["packages"], names, "macos|^sysmanage-nginx")
    assert {n for n in fb if n.startswith("pkg-")} == {
        f"pkg-2.9.4_freebsd{m}_{a}.pkg"
        for m in (14, 15)
        for a in ("riscv64", "powerpc64le")
    }
    assert {n for n in fb if n.startswith("sysmanage-3")} == {
        f"sysmanage-3.16.1.49-freebsd{m}{a}.pkg"
        for m in (14, 15)
        for a in ("", "-aarch64", "-riscv64", "-powerpc64le")
    }
    assert _picked(rows["freebsd"]["cross"], names) == {
        "sysmanage-postgresql18-server-18.7-freebsd-powerpc64le.pkg",
        "sysmanage-postgresql18-server-18.7-freebsd-riscv64.pkg",
    }
    assert _picked(rows["freebsd"]["nginx"], names) == {
        "sysmanage-nginx-3.16.1.49.pkg",
        "sysmanage-nginx-3.16.1.49-freebsd-riscv64.pkg",
        "sysmanage-nginx-3.16.1.49-freebsd-powerpc64le.pkg",
    }
    assert _picked(rows["netbsd"]["cross"], names) == {
        "sysmanage-postgresql18-server-18.7-netbsd11-riscv64.tgz"
    }
    assert _picked(rows["netbsd"]["nginx"], names, "openbsd") == {
        "sysmanage-nginx-3.16.1.49-netbsd.tgz",
        "sysmanage-nginx-3.16.1.49-netbsd11-riscv64.tgz",
    }
    nb = _picked(rows["netbsd"]["packages"], names, "macos|^sysmanage-nginx")
    assert "sysmanage-3.16.1.49-netbsd11-riscv64.tgz" in nb
    assert not any("postgresql" in n for n in nb | fb)
    ob = _picked(rows["openbsd"]["packages"], names, "macos|^sysmanage-nginx")
    assert ob == {
        f"sysmanage-3.16.1.49-openbsd{r}{a}.tgz"
        for r in (79, 80)
        for a in ("", "-arm64", "-riscv64")
    }


def test_agent_media_take_the_netbsd_riscv64_sudo_stand_in():
    rows = _patterns("agent", "sysmanage-agent")
    names = AGENT_3_16_1_51
    assert _picked(rows["netbsd"]["cross"], names) == {
        "sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz"
    }
    assert _picked(rows["freebsd"]["cross"], names) == set()
    nb = _picked(rows["netbsd"]["packages"], names, "macos|^sysmanage-nginx")
    assert nb == {
        "sysmanage-agent-3.16.1.51-netbsd10-aarch64.tgz",
        "sysmanage-agent-3.16.1.51-netbsd11-aarch64.tgz",
        "sysmanage-agent-3.16.1.51-netbsd11-riscv64.tgz",
        "sysmanage-agent-3.16.1.51-netbsd11.tgz",
        "sysmanage-agent-3.16.1.51.tgz",
    }
    fb = _picked(rows["freebsd"]["packages"], names, "macos|^sysmanage-nginx")
    assert len([n for n in fb if n.startswith("pkg-")]) == 4
    assert len([n for n in fb if n.startswith("sysmanage-agent-")]) == 8
