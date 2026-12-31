# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The air-gap ISO's BSD dependency closures (ROADMAP 28.35):
scripts/airgap_bsd_match.py (metadata, signatures, checksums, version
matching, closure order), the pure parts of scripts/airgap_bsd_deps.py and
installer/airgap-bundle/bsd-deps.sh.  The fixtures in
tests/fixtures/airgap_bsd/ are cut from the real FreeBSD 15 amd64,
NetBSD 10.1 x86_64 and OpenBSD 8.0 amd64 repositories."""

import base64
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "airgap_bsd"
sys.path.insert(0, str(REPO / "scripts"))

# pylint: disable=wrong-import-position,import-error
import airgap_bsd_deps as deps  # noqa: E402
import airgap_bsd_match as m  # noqa: E402

# OpenBSD 8.0's base-set key (/etc/signify/openbsd-80-base.pub), which signs
# the real amd64/SHA256.sig fixture.
OPENBSD_80_BASE_KEY = "RWSMSt0erHTctUxq2JDAgQRo64ztikp8JvQeiSPte3NZ0Geou0TkTEiE"


def _fixture(name):
    return (FIXTURES / name).read_bytes()


# ---------------------------------------------------------------------------
# Versions and patterns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "older,newer",
    [
        ("1.30.9", "1.30.10"),
        ("10.48", "10.48nb1"),
        ("10.48nb1", "10.49"),
        ("1.0rc1", "1.0"),
        ("1.0alpha", "1.0beta"),
        ("1.9.17", "1.9.17p1"),
    ],
)
def test_netbsd_dewey_order(older, newer):
    assert m.dewey_cmp(older, newer) == -1
    assert m.dewey_cmp(newer, older) == 1
    assert m.dewey_cmp(newer, newer) == 0


@pytest.mark.parametrize(
    "pattern,name,expected",
    [
        ("pcre2>=10.48nb1", "pcre2-10.49", True),
        ("pcre2>=10.48nb1", "pcre2-10.48", False),
        ("brotli>=1.0.1", "brotli-1.2.1", True),
        ("postgresql18-client>=18<19", "postgresql18-client-18.7", True),
        ("postgresql18-client>=18<18.5", "postgresql18-client-18.7", False),
        ("nginx-[0-9]*", "nginx-1.30.9", True),
        ("nginx-[0-9]*", "nginx-devel-1.31.0", False),
        ("{sudo,doas}-[0-9]*", "sudo-1.9.17p1", True),
        ("{sudo,doas}-[0-9]*", "opendoas-6.8", False),
    ],
)
def test_netbsd_match(pattern, name, expected):
    assert m.netbsd_match(pattern, name) is expected


@pytest.mark.parametrize(
    "older,newer",
    [
        ("3.14.7p0", "3.14.11"),
        ("2.41.5", "2.41.5p1"),
        ("1.0rc1", "1.0"),
        ("1.0", "1.0a"),
        ("3.6.13p2v0", "4.0"),
        ("4.0", "3.6.13p2v1"),
    ],
)
def test_openbsd_version_order(older, newer):
    assert m.openbsd_cmp(older, newer) == -1
    assert m.openbsd_cmp(newer, older) == 1


@pytest.mark.parametrize(
    "pattern,name,expected",
    [
        ("py3-yaml-*", "py3-yaml-6.0.3p0", True),
        ("py3-yaml-*", "py3-yamlfix-1.0", False),
        ("python->=3.14", "python-3.14.11", True),
        ("python->=3.13,<3.14", "python-3.14.11", False),
        ("python->=3.13,<3.14", "python-3.13.9p1", True),
        # A spec with no pN ignores the package's patch level, as pkg_add does.
        ("py3-pydantic-core-=2.41.5", "py3-pydantic-core-2.41.5p1", True),
        ("py3-pydantic-core-=2.41.5p0", "py3-pydantic-core-2.41.5p1", False),
        ("py3-x-<2.41.5", "py3-x-2.41.5p1", False),
        ("postgresql-client-*", "postgresql-client-18.7", True),
        ("quirks-*", "quirks-7.228", True),
        ("sqlite3-*|sqlite-*", "sqlite-2.8", True),
        ("vim-*-no_x11", "vim-9.1.1p0-no_x11", True),
        ("vim-*-no_x11", "vim-9.1.1p0-gtk3", True),
        ("vim->=9-no_x11", "vim-9.1.1p0-gtk3", False),
    ],
)
def test_openbsd_match(pattern, name, expected):
    assert m.openbsd_match(pattern, name) is expected


def test_openbsd_best_prefers_newest_then_no_flavor():
    names = [
        "python-3.14.7p0",
        "python-3.14.11",
        "python-3.13.9",
        "vim-9.1p0-gtk3",
        "vim-9.1p0",
    ]
    assert m.openbsd_best("python->=3.14", names) == "python-3.14.11"
    assert m.openbsd_best("vim-*", names) == "vim-9.1p0"
    assert m.openbsd_best("nope-*", names) is None


def test_openbsd_split():
    assert m.openbsd_split("py3-foo-1.2p0-flavor") == ("py3-foo", "1.2p0", "flavor")
    assert m.openbsd_split("quirks-7.228") == ("quirks", "7.228", "")
    assert m.openbsd_split("noversion") == ("noversion", "", "")


# ---------------------------------------------------------------------------
# Metadata parsing
# ---------------------------------------------------------------------------


def test_parse_packagesite_real_cut():
    catalog = m.parse_packagesite(_fixture("freebsd15-packagesite-cut.yaml").decode())
    assert catalog["nginx"]["deps"] == ["pcre2"]
    assert catalog["nginx"]["version"] == "1.30.9_1,3"
    assert catalog["python312"]["deps"] == [
        "expat",
        "gettext-runtime",
        "libffi",
        "mpdecimal",
        "readline",
    ]
    assert catalog["indexinfo"]["path"].startswith("All/Hashed/indexinfo-0.3.1_1~")
    assert catalog["indexinfo"]["size"] == 6046


def test_freebsd_manifest_deps():
    manifest = json.dumps({"name": "x", "deps": {"sudo": {"origin": "security/sudo"}}})
    assert m.freebsd_manifest_deps(manifest) == ["sudo"]
    assert m.freebsd_manifest_deps(json.dumps({"name": "x"})) == []


def test_parse_pkg_summary_real_cut():
    catalog = m.parse_pkg_summary(_fixture("netbsd101-pkg_summary-cut").decode())
    assert catalog["nginx-1.30.9"]["deps"] == ["brotli>=1.0.1", "pcre2>=10.48nb1"]
    assert catalog["nginx-1.30.9"]["file"] == "nginx-1.30.9.tgz"
    assert catalog["nginx-1.30.9"]["size"] == 469472
    assert (
        m.netbsd_best("postgresql18-client-[0-9]*", catalog)
        == "postgresql18-client-18.7"
    )
    assert (
        m.netbsd_best("postgresql*-client-[0-9]*", catalog)
        == "postgresql18-client-18.7"
    )
    assert m.netbsd_best("mysql-[0-9]*", catalog) is None


def test_parse_sha_list_real_cut():
    sums = m.parse_sha_list(_fixture("netbsd101-SHA512-cut").decode())
    assert set(sums) == {"nginx-1.30.9.tgz", "pcre2-10.49.tgz", "pkg_summary.gz"}
    assert all(len(v) == 128 for v in sums.values())


def test_plus_contents_deps():
    contents = (
        "@name sysmanage-3.16.1.22\n"
        "@depend databases/postgresql,-main:postgresql-client-*:postgresql-client-18.6\n"
        "@depend lang/python/3,-main:python->=3.14:python-3.14.7p0\n"
        "@pkgdep nginx-[0-9]*\n"
        "@comment not a dependency\n"
    )
    assert m.plus_contents_deps(contents) == [
        "postgresql-client-*",
        "python->=3.14",
        "nginx-[0-9]*",
    ]


# ---------------------------------------------------------------------------
# Checksums
# ---------------------------------------------------------------------------

# indexinfo-0.3.1_1 (FreeBSD:15:amd64): BLAKE2b of the real package file and
# the catalog's sum for it.
INDEXINFO_BLAKE2B = (
    "4223c9bfdd872bf255fe7631909ad94a4f017a5e32fbadce70528b22926fd27e"
    "11a7c06c948faf92add14ff86fd2d84eddbc8bfda47543bcf1cd5dc70764aa0d"
)


def test_pkg_base32_matches_the_real_catalog():
    catalog = m.parse_packagesite(_fixture("freebsd15-packagesite-cut.yaml").decode())
    want = catalog["indexinfo"]["sum"]
    assert want == "2$" + m.pkg_base32(bytes.fromhex(INDEXINFO_BLAKE2B))


def test_freebsd_sum_types():
    data = b"package bytes"
    assert m.freebsd_sum_matches(data, "1$" + hashlib.sha256(data).hexdigest())
    assert m.freebsd_sum_matches(data, hashlib.sha256(data).hexdigest())
    assert m.freebsd_sum_matches(
        data, "2$" + m.pkg_base32(hashlib.blake2b(data).digest())
    )
    assert m.freebsd_sum_matches(
        data, "5$" + m.pkg_base32(hashlib.blake2s(data).digest())
    )
    assert not m.freebsd_sum_matches(
        data + b"!", "1$" + hashlib.sha256(data).hexdigest()
    )
    with pytest.raises(m.ResolveError):
        m.freebsd_sum_matches(data, "9$abc")


def test_sha_matches_forms():
    data = b"x"
    assert m.sha_matches(data, hashlib.sha512(data).hexdigest())
    assert m.sha_matches(data, hashlib.sha256(data).hexdigest())
    b64 = base64.b64encode(hashlib.sha256(data).digest()).decode()
    assert m.sha_matches(data, b64)
    assert not m.sha_matches(b"y", b64)


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


def test_freebsd_real_repository_key_is_trusted():
    pub = _fixture("freebsd-packagesite.pub")
    assert hashlib.sha256(pub).hexdigest() in m.FREEBSD_REPO_FINGERPRINTS


def _rsa_pair():
    # pylint: disable=import-outside-toplevel
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def sign(data):
        digest = hashlib.sha256(data).hexdigest().encode()
        return key.sign(digest, padding.PKCS1v15(), hashes.SHA256())

    return pem, sign


def test_freebsd_catalog_signature(monkeypatch):
    pem, sign = _rsa_pair()
    catalog = _fixture("freebsd15-packagesite-cut.yaml")
    sig = sign(catalog)
    # An untrusted key is refused even with a valid signature.
    with pytest.raises(m.ResolveError, match="not a trusted"):
        m.freebsd_verify_catalog(catalog, sig, pem)
    monkeypatch.setattr(
        m, "FREEBSD_REPO_FINGERPRINTS", frozenset({hashlib.sha256(pem).hexdigest()})
    )
    m.freebsd_verify_catalog(catalog, sig, pem)
    tampered = catalog.replace(b'"pcre2"', b'"evil2"', 1)
    with pytest.raises(m.ResolveError, match="signature"):
        m.freebsd_verify_catalog(tampered, sig, pem)


def test_signify_real_openbsd_80():
    signed = _fixture("openbsd80-amd64-SHA256.sig")
    message = m.signify_verify(signed, OPENBSD_80_BASE_KEY)
    assert message.startswith(b"SHA256 (BOOTIA32.EFI) = ")
    assert "bsd.rd" in m.parse_sha_list(message.decode())


def test_signify_tampered_copy_is_refused():
    signed = _fixture("openbsd80-amd64-SHA256.sig")
    tampered = signed.replace(b"SHA256 (bsd.rd) = ", b"SHA256 (bsd.rd) = 0", 1)
    assert tampered != signed
    with pytest.raises(m.ResolveError, match="does not verify"):
        m.signify_verify(tampered, OPENBSD_80_BASE_KEY)


def test_signify_wrong_key_and_garbage():
    signed = _fixture("openbsd80-amd64-SHA256.sig")
    # The package key is a different key number than the base key.
    with pytest.raises(m.ResolveError, match="another key"):
        m.signify_verify(signed, m.OPENBSD_PKG_KEYS["8.0"])
    with pytest.raises(m.ResolveError, match="not a signify"):
        m.signify_verify(b"SHA256 (x) = y\n", OPENBSD_80_BASE_KEY)
    with pytest.raises(m.ResolveError, match="malformed"):
        m.signify_verify(b"untrusted comment: x\nRWQ=\nbody\n", OPENBSD_80_BASE_KEY)


# ---------------------------------------------------------------------------
# Closure
# ---------------------------------------------------------------------------


def _assert_deps_first(order, deps_of):
    pos = {pkg: i for i, pkg in enumerate(order)}
    for pkg, pkg_deps in deps_of.items():
        for dep in pkg_deps:
            if dep in pos and pkg in pos:
                assert pos[dep] < pos[pkg], f"{dep} must come before {pkg}"


def test_closure_freebsd_real_cut():
    catalog = m.parse_packagesite(_fixture("freebsd15-packagesite-cut.yaml").decode())

    def lookup(spec):
        entry = catalog.get(spec)
        return (spec, entry["deps"]) if entry else None

    order, missing = m.closure(["py312-packaging", "nginx"], lookup)
    assert set(order) == {
        "indexinfo",
        "libffi",
        "python312",
        "py312-packaging",
        "pcre2",
        "nginx",
    }
    assert sorted(missing) == ["expat", "gettext-runtime", "mpdecimal", "readline"]
    _assert_deps_first(order, {k: v["deps"] for k, v in catalog.items()})


def test_closure_netbsd_real_cut():
    catalog = m.parse_pkg_summary(_fixture("netbsd101-pkg_summary-cut").decode())

    def lookup(spec):
        name = m.netbsd_best(spec, catalog)
        return (name, catalog[name]["deps"]) if name else None

    order, missing = m.closure(["sudo-[0-9]*", "nginx-[0-9]*", "nope-[0-9]*"], lookup)
    assert order.index("brotli-1.2.1") < order.index("nginx-1.30.9")
    assert order.index("pcre2-10.49") < order.index("nginx-1.30.9")
    assert "sudo-1.9.17p1" in order
    assert missing == ["nope-[0-9]*"]


def test_closure_cycle_and_shared_dependency():
    graph = {"a": ["b", "c"], "b": ["c"], "c": ["a"], "d": ["c"]}
    order, missing = m.closure(
        ["a", "d"], lambda s: (s, graph[s]) if s in graph else None
    )
    assert sorted(order) == ["a", "b", "c", "d"]
    assert order.index("c") < order.index("b") < order.index("a")
    assert order.index("c") < order.index("d")
    assert not missing


# ---------------------------------------------------------------------------
# airgap_bsd_deps: what goes beside our packages
# ---------------------------------------------------------------------------


def test_extras_server_postgresql():
    assert deps.extras("freebsd", "server", ["postgresql18-client", "nginx"]) == [
        "postgresql18-server"
    ]
    assert deps.extras("netbsd", "server", ["postgresql18-client-[0-9]*"]) == [
        "postgresql18-server-[0-9]*"
    ]
    assert deps.extras("openbsd", "server", ["postgresql-client-*"]) == [
        "quirks-*",
        "postgresql-server-*",
    ]
    # A build that bundles its own client still gets the server.
    assert deps.extras("freebsd", "server", ["nginx"], "18") == ["postgresql18-server"]
    assert deps.extras("netbsd", "server", ["nginx-[0-9]*"], "18") == [
        "postgresql18-server-[0-9]*"
    ]
    assert not deps.extras("netbsd", "server", ["nginx-[0-9]*"])


def test_extras_agent_sudo():
    assert deps.extras("freebsd", "agent", ["python312"]) == ["sudo"]
    assert deps.extras("freebsd", "agent", ["sudo", "python312"]) == []
    assert deps.extras("netbsd", "agent", []) == ["sudo-[0-9]*"]
    assert deps.extras("openbsd", "agent", ["python->=3.14"]) == ["quirks-*"]


def test_pg_major_takes_the_newest_client():
    targets = {
        "15-amd64": {"roots": ["postgresql18-client", "nginx"]},
        "14-amd64": {"roots": ["postgresql17-client-[0-9]*"]},
        "15-aarch64": {"roots": ["nginx"]},
    }
    assert deps.pg_major(targets) == "18"
    assert deps.pg_major({"x": {"roots": ["nginx"]}}) == ""


def test_fetch_refuses_plain_http():
    with pytest.raises(m.ResolveError, match="non-https"):
        deps.fetch("http://pkg.freebsd.org/x")


def test_main_usage():
    assert deps.main(["airgap_bsd_deps.py"]) == 2
    assert deps.main(["x", "solaris", "a", "agent", "c"]) == 2


def test_main_writes_manifest_lines(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        deps,
        "discover",
        lambda _os, _dir: {"15-amd64": {"roots": ["nginx"], "release": None}},
    )
    seen = {}

    def fake_stage(osname, key, target, product, _cache, _out):
        seen.update(os=osname, key=key, product=product, pg=target["pg_major"])
        return f"deps/{key}/ (3 packages)"

    monkeypatch.setattr(deps, "stage_target", fake_stage)
    assert deps.main(["x", "freebsd", str(tmp_path), "server", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "15-amd64\tdeps/15-amd64/ (3 packages)\n"
    assert seen == {"os": "freebsd", "key": "15-amd64", "product": "server", "pg": ""}


# ---------------------------------------------------------------------------
# bsd-deps.sh (install side) and the builder's wiring
# ---------------------------------------------------------------------------

BSD_DEPS_SH = REPO / "installer" / "airgap-bundle" / "bsd-deps.sh"
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
@pytest.mark.parametrize(
    "args,key",
    [
        ("openbsd 8 80 amd64", "80-amd64"),
        ("freebsd 15 151 aarch64", "15-aarch64"),
        ("netbsd 10 101 amd64", "10-amd64"),
    ],
)
def test_bsd_deps_key(args, key):
    out = subprocess.run(
        ["sh", "-c", f'. "$0"; bsd_deps_key {args}', str(BSD_DEPS_SH)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == key


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
def test_bsd_install_deps_installs_in_order_skipping_installed(tmp_path):
    """Stub pkg(8): installed packages are skipped, the rest are added in
    ORDER, dependencies with -A (automatic)."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "calls"
    (stubs / "pkg").write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'case "$1" in -N) exit 0 ;; info) [ "$3" = libffi ] && exit 0; exit 1 ;; esac\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (stubs / "pkg").chmod(0o755)
    key_dir = tmp_path / "media" / "deps" / "15-amd64"
    key_dir.mkdir(parents=True)
    (key_dir / "ORDER").write_text(
        "libffi libffi-3.8.0_1.pkg auto\n"
        "python312 python312-3.12.16_1.pkg auto\n"
        "sudo sudo-1.9.17p2.pkg manual\n",
        encoding="utf-8",
    )
    script = (
        f'. "$0"; BSD_DEPS_PATH="{stubs}"; SUDO=; bsd_install_deps freebsd 15-amd64'
    )
    subprocess.run(
        ["sh", "-c", script, str(BSD_DEPS_SH)],
        cwd=tmp_path / "media",
        capture_output=True,
        text=True,
        check=True,
    )
    adds = [line for line in log.read_text().splitlines() if line.startswith("add")]
    assert adds == [
        f"add -A {key_dir}/python312-3.12.16_1.pkg",
        f"add {key_dir}/sudo-1.9.17p2.pkg",
    ]


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
def test_bsd_install_deps_without_folder_is_a_note(tmp_path):
    out = subprocess.run(
        ["sh", "-c", '. "$0"; bsd_install_deps netbsd 11-riscv64', str(BSD_DEPS_SH)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "no operating-system packages for 11-riscv64" in out.stdout


def _netbsd_add(tmp_path, cert: bool, host_conf: str = ""):
    """bsd-deps.sh's NetBSD install of a sysmanage stand-in and of an OS
    package, with a stub pkg_add that records its arguments and the -C file."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "calls"
    (stubs / "pkg_add").write_text(
        "#!/bin/sh\n" f'echo "$*" >> "{log}"\n'
        # PATH is only the stubs (bsd-deps.sh's env PATH=...): cat by path
        f'if [ "$1" = -C ]; then {shutil.which("cat")} "$2" >> "{log}"; fi\n'
        "exit 0\n",
        encoding="utf-8",
    )
    (stubs / "pkg_add").chmod(0o755)
    (stubs / "pkg_info").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (stubs / "pkg_info").chmod(0o755)
    key_dir = tmp_path / "media" / "deps" / "11-riscv64"
    key_dir.mkdir(parents=True)
    (key_dir / "ORDER").write_text(
        "libffi libffi-3.4.6.tgz auto\n"
        "sysmanage-sudo-1.9.17p2 sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz manual\n",
        encoding="utf-8",
    )
    crt = tmp_path / "sysmanage-pkg.crt"
    if cert:
        crt.write_text("x", encoding="utf-8")
    host = tmp_path / "pkg_install.conf"
    host.write_text(host_conf, encoding="utf-8")
    script = (
        f'SYSMANAGE_PKG_CERT="{crt}"; SYSMANAGE_HOST_PKG_CONF="{host}"; . "$0"; '
        f'BSD_DEPS_PATH="{stubs}"; SUDO=; TMPDIR="{tmp_path}"; '
        "bsd_install_deps netbsd 11-riscv64"
    )
    subprocess.run(
        ["sh", "-c", script, str(BSD_DEPS_SH)],
        cwd=tmp_path / "media",
        capture_output=True,
        text=True,
        check=True,
    )
    return log.read_text(encoding="utf-8").splitlines(), key_dir, crt


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
def test_netbsd_stand_ins_require_the_signature_where_the_host_trusts_it(tmp_path):
    calls, key_dir, crt = _netbsd_add(
        tmp_path, True, "PKG_PATH=/x\nVERIFIED_INSTALLATION=never\n"
    )
    assert calls[0] == f"-A {key_dir}/libffi-3.4.6.tgz"
    assert calls[1].startswith("-C ") and calls[1].endswith(
        f" {key_dir}/sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz"
    )
    # the host's own settings kept, the signature ones replaced
    assert calls[2:] == [
        "PKG_PATH=/x",
        "VERIFIED_INSTALLATION=always",
        f"CERTIFICATE_ANCHOR_PKGS={crt}",
    ]
    # the per-command file is removed afterwards
    assert not list(tmp_path.glob("sysmanage-pkg_install.*"))


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs a POSIX sh")
def test_netbsd_hosts_without_the_certificate_install_as_before(tmp_path):
    calls, key_dir, _ = _netbsd_add(tmp_path, False)
    assert calls == [
        f"-A {key_dir}/libffi-3.4.6.tgz",
        f"{key_dir}/sysmanage-sudo-1.9.17p2-netbsd11-riscv64.tgz",
    ]


def test_the_netbsd_package_itself_uses_the_same_trust_anchor():
    text = BUILDER.read_text(encoding="utf-8")
    installer = text[text.index("_write_bsd_installer() {") :]
    installer = installer[: installer.index("\nBSDINSTALL\n")]
    last = installer[installer.rindex("bsd_netbsd_verify_conf") :]
    assert 'pkg_add -f \\${CONF:+-C "\\$CONF"} "./\\$ARTIFACT"' in last


def test_builder_stages_and_installs_the_dependencies():
    text = BUILDER.read_text(encoding="utf-8")
    build_bsd = text[text.index("_build_bsd() {") :]
    build_bsd = build_bsd[: build_bsd.index("\n}\n")]
    assert build_bsd.index("_stage_openbao") < build_bsd.index("_stage_bsd_deps")
    assert "_manifest bsd-os-dependencies" in text
    assert "airgap-bundle/bsd-deps.sh" in text
    installer = text[text.index("_write_bsd_installer() {") :]
    installer = installer[: installer.index("\nBSDINSTALL\n")]
    assert installer.index("bsd_install_deps") < installer.index('echo "Installing')


def _tgz(path, members):
    # pylint: disable=import-outside-toplevel
    import io
    import tarfile

    with tarfile.open(path, "w:gz") as tar:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


@pytest.mark.skipif(shutil.which("tar") is None, reason="needs tar")
def test_discover_keys_match_install_sh(tmp_path):
    """The keys discover() writes are the ones install.sh computes from
    uname: <major>-<arch> (FreeBSD, NetBSD), <release>-<arch> (OpenBSD)."""
    fbsd = tmp_path / "freebsd" / "packages"
    fbsd.mkdir(parents=True)
    manifest = json.dumps({"name": "sysmanage-agent", "deps": {"python312": {}}})
    _tgz(fbsd / "sysmanage-agent-1.0-freebsd15-aarch64.pkg", {"+MANIFEST": manifest})
    _tgz(fbsd / "sysmanage-agent-1.0-freebsd14.pkg", {"+MANIFEST": manifest})
    _tgz(fbsd / "pkg-2.9.4_freebsd15_riscv64.pkg", {"+MANIFEST": "{}"})
    assert deps.discover("freebsd", tmp_path / "freebsd") == {
        "14-amd64": {"roots": ["python312"], "release": None},
        "15-aarch64": {"roots": ["python312"], "release": None},
    }

    obsd = tmp_path / "openbsd" / "packages"
    obsd.mkdir(parents=True)
    contents = "@name sysmanage-agent-1.0p0\n@depend lang/python/3:python->=3.14:python-3.14.7\n"
    _tgz(obsd / "sysmanage-agent-1.0-openbsd80-arm64.tgz", {"+CONTENTS": contents})
    restate = tmp_path / "openbsd" / "restate"
    restate.mkdir()
    _tgz(
        restate / "restate-5.6-openbsd-8.0-amd64.tgz",
        {"+CONTENTS": "@depend x:zstd-*:zstd-1\n"},
    )
    assert deps.discover("openbsd", tmp_path / "openbsd") == {
        "80-aarch64": {"roots": ["python->=3.14"], "release": None},
        "80-amd64": {"roots": ["zstd-*"], "release": None},
    }

    nbsd = tmp_path / "netbsd" / "packages"
    nbsd.mkdir(parents=True)
    _tgz(
        nbsd / "sysmanage-agent-1.0.tgz",
        {
            "+CONTENTS": "@name sysmanage-agent-1.0\n@pkgdep sudo-[0-9]*\n",
            "+BUILD_INFO": "MACHINE_ARCH=x86_64\nOS_VERSION=10.1\n",
        },
    )
    assert deps.discover("netbsd", tmp_path / "netbsd") == {
        "10-amd64": {"roots": ["sudo-[0-9]*"], "release": "10.1"},
    }
