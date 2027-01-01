# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The macOS server on the air-gap media (ROADMAP 28.35, 2026-12-27):
PostgreSQL (EnterpriseDB's macOS zip, installer/airgap-bundle/
macos-postgresql.sh) and sysmanage-nginx (installer/nginx-pq/
package-macos.sh, built by the macOS package job), staged by
scripts/buildAirGapBundle.sh.  No network and no Mac: the scripts run on
Linux with stub commands where they would touch macOS."""

import os
import re
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"
PG_SCRIPT = REPO / "installer" / "airgap-bundle" / "macos-postgresql.sh"
PACKAGER = REPO / "installer" / "nginx-pq" / "package-macos.sh"
POSTINSTALL = REPO / "installer" / "macos" / "postinstall.sh"
WORKFLOW = REPO / ".github" / "workflows" / "build-and-release.yml"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _func(name: str) -> str:
    text = _read(BUILDER)
    start = text.index(f"\n{name}() {{") + 1
    return text[start : text.index("\n}\n", start) + 3]


def _pin(name: str) -> str:
    match = re.search(rf'^{name}="([^"]*)"$', _read(PG_SCRIPT), re.M)
    assert match, name
    return match.group(1)


# --- pins and staging -------------------------------------------------------


def test_pins_are_well_formed():
    assert re.fullmatch(
        r"postgresql-\d+\.\d+-\d+-osx-binaries\.zip", _pin("PG_ZIP_NAME")
    )
    assert re.fullmatch(r"[0-9a-f]{64}", _pin("PG_ZIP_SHA256"))
    assert re.fullmatch(r"[0-9a-f]{128}", _pin("PG_ZIP_SHA512"))
    assert _pin("PG_TEAM") == "26QKX55P9K"  # EnterpriseDB Corporation
    assert _pin("PG_ZIP_NAME").split("-")[1].split(".")[0] == _pin("PG_MAJOR")


@pytest.mark.parametrize(
    "var", ["PG_ZIP_NAME", "PG_ZIP_SHA256", "PG_ZIP_SHA512", "PG_TEAM"]
)
def test_builder_reads_the_same_pins(var):
    script = (
        f"SCRIPT_DIR={REPO / 'scripts'}\n"
        + _func("_pg_macos_pin")
        + f"_pg_macos_pin {var}\n"
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == _pin(var)


def test_builder_checks_digests_and_signatures_and_fails_the_build():
    body = _func("_stage_postgresql_macos")
    for needle in (
        'sha256sum "$zip"',
        'sha512sum "$zip"',
        'airgap_macho_sign.py" verify-tree --team',
        "_signature_failure",
        "_manifest postgresql-macos macos",
        "macos-postgresql.sh",
    ):
        assert needle in body, needle
    macos = _func("build_macos")
    server = macos[macos.index('if [[ "$PRODUCT" == "server" ]]') :]
    assert server.index("_stage_postgresql_macos") < server.index("else")


def test_media_installer_orders_postgresql_nginx_and_the_package():
    macos = _func("build_macos")
    order = [
        "macos-postgresql.sh install",
        "sudo tar -xzpf",
        "sudo installer -pkg",
        "macos-postgresql.sh configure",
    ]
    places = [macos.index(n) for n in order]
    assert places == sorted(places)
    assert 'sysmanage-nginx-*-macos-"\\$ARCH".tar.gz' in macos
    assert "! command -v nginx" in macos


def test_nginx_pattern_takes_both_macos_archives():
    script = _func("_nginx_pattern") + "_nginx_pattern macos\n"
    pattern = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout.strip()
    names = [
        "sysmanage-nginx-3.16.1.60-macos-arm64.tar.gz",
        "sysmanage-nginx-3.16.1.60-macos-x86_64.tar.gz",
        "sysmanage-nginx-3.16.1.60-macos-arm64.tar.gz.sha256",
        "sysmanage-nginx-3.16.1.60.pkg",
    ]
    assert [n for n in names if re.search(pattern, n)] == names[:2]


def test_inventory_lists_the_macos_postgresql_and_nginx():
    inv = yaml.safe_load(_read(REPO / "bundled-components.yaml"))
    items = {i["id"]: i for i in inv["airgap"]["iso_items"]}
    assert items["postgresql-macos"].get("base") is True
    comps = {c["id"]: c for c in inv["components"]}
    pins = {p.get("var") for p in comps["server-postgresql-macos"]["pins"]}
    assert {"PG_ZIP_NAME", "PG_ZIP_SHA256", "PG_ZIP_SHA512"} <= pins
    downloads = {d["id"]: d for d in inv["airgap"]["install_downloads"]}
    assert downloads["server-nginx-macos"]["iso"] == "sysmanage-nginx"


# --- macos-postgresql.sh, run on Linux --------------------------------------


def _stubs(tmp_path: Path) -> dict:
    stub = tmp_path / "stub"
    stub.mkdir(exist_ok=True)
    for name, body in {
        "lsof": "exit 1",
        "codesign": 'echo "codesign must not run before the pins match" >&2; exit 9',
    }.items():
        if not (stub / name).exists():
            (stub / name).write_text(f"#!/bin/sh\n{body}\n")
            (stub / name).chmod(0o755)
    return {"PATH": f"{stub}:/usr/bin:/bin", "PG_HOME": str(tmp_path / "pg" / "18")}


def _run(tmp_path, *args, env=None):
    media = tmp_path / "media"
    media.mkdir(exist_ok=True)
    script = media / "macos-postgresql.sh"
    script.write_text(_read(PG_SCRIPT))
    full = {**_stubs(tmp_path), **(env or {})}
    return subprocess.run(
        ["sh", str(script), *args],
        capture_output=True,
        text=True,
        env=full,
        check=False,
    )


def test_install_refuses_a_zip_that_misses_its_pins(tmp_path):
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / _pin("PG_ZIP_NAME")).write_bytes(b"not the real zip")
    res = _run(tmp_path, "install")
    assert res.returncode == 1
    assert "does not match its pinned SHA-256 and SHA-512" in res.stderr
    assert not (tmp_path / "pg").exists()


def test_install_without_the_zip_only_warns(tmp_path):
    res = _run(tmp_path, "install")
    assert res.returncode == 0 and "media carry no PostgreSQL" in res.stdout


def test_install_leaves_an_existing_postgresql_alone(tmp_path):
    (tmp_path / "pg" / "18").mkdir(parents=True)
    res = _run(tmp_path, "install")
    assert res.returncode == 0 and "already exists" in res.stdout


def test_install_leaves_a_busy_port_alone(tmp_path):
    _stubs(tmp_path)
    (tmp_path / "stub" / "lsof").write_text("#!/bin/sh\nexit 0\n")
    res = _run(tmp_path, "install")
    assert res.returncode == 0 and "port 5432" in res.stdout


EXAMPLE = """server:
  port: 8080
registry:
  user: "sysmanage"
  password: "CHANGE_ME_IN_PRODUCTION"
  host: "localhost"
security:
  password: "CHANGE_ME_TOO"
"""


def _configure(tmp_path, text, name="sysmanage.yaml"):
    secrets = tmp_path / "pg" / "18"
    secrets.mkdir(parents=True, exist_ok=True)
    (secrets / "sysmanage-password.txt").write_text(
        "postgres superuser: SUPER\nsysmanage: Gen3rated\n"
    )
    config = tmp_path / "sysmanage.yaml"
    if text is not None:
        (tmp_path / name).write_text(text)
    res = _run(tmp_path, "configure", env={"SYSMANAGE_CONFIG": str(config)})
    return res, tmp_path / name


def test_configure_replaces_only_the_registry_placeholder(tmp_path):
    res, path = _configure(tmp_path, EXAMPLE)
    assert res.returncode == 0, res.stderr
    out = path.read_text()
    assert 'password: "Gen3rated"   # generated by the air-gap installer' in out
    assert 'password: "CHANGE_ME_TOO"' in out  # another block's untouched
    assert out.count("Gen3rated") == 1


def test_configure_keeps_a_password_already_set(tmp_path):
    res, path = _configure(tmp_path, EXAMPLE.replace("CHANGE_ME_IN_PRODUCTION", "mine"))
    assert "already set" in res.stdout and 'password: "mine"' in path.read_text()


def test_configure_falls_back_to_the_example(tmp_path):
    res, path = _configure(tmp_path, EXAMPLE, name="sysmanage.yaml.example")
    assert "Gen3rated" in path.read_text() and "carries the password" in res.stdout


def test_configure_without_a_registry_line_warns(tmp_path):
    res, path = _configure(tmp_path, "server:\n  port: 1\n")
    assert "no registry.password line" in res.stdout
    assert path.read_text() == "server:\n  port: 1\n"


def test_install_checks_signatures_and_secrets_by_design():
    text = _read(PG_SCRIPT)
    install = text[text.index("cmd_install() {") :]
    assert install.index("digest_ok") < install.index("unpack")
    unpack = text[text.index("unpack() {") :]
    assert unpack.index("check_signatures") < unpack.index("mv ")
    for needle in (
        "codesign --verify --strict",
        "TeamIdentifier=$PG_TEAM",
        "-A scram-sha-256",
        "--locale-provider=builtin",
        "listen_addresses = 'localhost'",
        'chmod 600 "$PG_SECRETS"',
        "UserName</key><string>$PG_USER",
    ):
        assert needle in text, needle
    # The role's password reaches psql on stdin, never on its command line.
    assert re.search(
        r"printf \"CREATE ROLE sysmanage LOGIN PASSWORD '%s'.*\| *\n", text
    )


# --- sysmanage-nginx for macOS ----------------------------------------------


def test_package_macos_makes_the_archive(tmp_path):
    tree = tmp_path / "tree"
    nginx = tree / "usr/local/lib/sysmanage-nginx/sbin/nginx"
    nginx.parent.mkdir(parents=True)
    nginx.write_text("#!/bin/sh\n")
    nginx.chmod(0o755)
    (tree / "usr/local/lib/sysmanage-nginx/conf").mkdir()
    with tarfile.open(tmp_path / "tree.tar.gz", "w:gz") as tar:
        tar.add(tree, arcname=".")
    res = subprocess.run(
        [
            "sh",
            str(PACKAGER),
            str(tmp_path / "tree.tar.gz"),
            "3.16.1.60",
            "arm64",
            str(tmp_path / "out"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    out = tmp_path / "out" / "sysmanage-nginx-3.16.1.60-macos-arm64.tar.gz"
    with tarfile.open(out) as tar:
        names = {m.name.lstrip("./") for m in tar.getmembers()}
        assert {m.uid for m in tar.getmembers()} == {0}
        base = "usr/local/lib/sysmanage-nginx/libexec/"
        assert {
            f"{base}nginx.conf.sample",
            f"{base}com.sysmanage.nginx.plist",
            f"{base}enable-macos.sh",
        } <= names
        sample = tar.extractfile(f"./{base}nginx.conf.sample").read().decode()
        plist = tar.extractfile(f"./{base}com.sysmanage.nginx.plist").read().decode()
    assert "user _www;" in sample
    assert "include /usr/local/etc/nginx/servers/sysmanage-nginx.conf;" in sample
    assert "<string>daemon off;</string>" in plist and "com.sysmanage.nginx" in plist


@pytest.mark.parametrize("arch", ["ppc", ""])
def test_package_macos_refuses_another_processor(tmp_path, arch):
    res = subprocess.run(
        ["sh", str(PACKAGER), "x.tar.gz", "1.0", arch, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 2


def test_postinstall_prefers_sysmanage_nginx():
    text = _read(POSTINSTALL)
    block = text[text.index("SM_NGINX=/usr/local/lib/sysmanage-nginx") :]
    assert block.index('"$SM_NGINX/libexec/enable-macos.sh"') < block.index(
        "brew install nginx"
    )
    assert "/usr/local/etc/nginx/servers/sysmanage-nginx.conf" in block


def test_macos_package_job_builds_and_ships_it():
    text = _read(WORKFLOW)
    step = text[
        text.index("- name: Build sysmanage-nginx for macOS (arm64 and x86_64)") :
    ]
    step = step[: step.index("\n      - name:", 10)]
    assert "continue-on-error: true" in step
    assert "sudo arch -x86_64 /bin/sh installer/nginx-pq/build-nginx.sh" in step
    assert "lipo -archs" in step and "macos-sign.sh payload" in step
    assert "package-macos.sh" in step and 'shasum -a "$bits"' in step
    assert "for bits in 256 512" in step
    assert text.count("installer/dist/sysmanage-nginx-*-macos-*.tar.gz\n") >= 1
    late = text[text.index("- name: Gather the late files") :]
    assert 'find late -name "sysmanage-nginx-*-macos-*.tar.gz"' in late[:2000]
    assert os.path.basename(str(PACKAGER)) == "package-macos.sh"
