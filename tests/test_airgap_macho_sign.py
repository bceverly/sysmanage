# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""scripts/airgap_macho_sign.py: Apple code signatures checked on Linux, for
the macOS PostgreSQL on the server's air-gap media (ROADMAP 28.35,
2026-12-27).  The Mach-O files and the certificate chain (a stand-in "Apple
Root CA" and a Developer ID Application certificate with Apple's critical
marker) are made here with OpenSSL; checked against EnterpriseDB's real
PostgreSQL 18.7 zip by hand on 2026-12-27 (190/190 programs and libraries).
"""

import hashlib
import importlib.util
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "airgap_macho_sign.py"
TEAM = "TEAM123456"

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="needs openssl, as the builder does"
)


def _load():
    spec = importlib.util.spec_from_file_location("airgap_macho_sign", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODULE = _load()


def _module():
    return MODULE


def _ssl(*args, cwd):
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture(scope="module")
def chain(tmp_path_factory):
    """root.pem (the stand-in root), dev.pem/dev.key (Developer ID of TEAM),
    other.pem/other.key (same team, an unknown critical extension)."""
    d = tmp_path_factory.mktemp("chain")
    _ssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "root.key",
         "-out", "root.pem", "-days", "30", "-subj", "/CN=Test Apple Root CA",
         "-addext", "basicConstraints=critical,CA:TRUE",
         "-addext", "keyUsage=critical,keyCertSign,cRLSign", cwd=d)  # fmt: skip
    for name, extra in (
        ("dev", ""),
        ("other", "1.3.6.1.4.1.99999.1=critical,DER:0500\n"),
    ):
        (d / f"{name}.ext").write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\n"
            "extendedKeyUsage=critical,codeSigning\n"
            "1.2.840.113635.100.6.1.13=critical,DER:0500\n" + extra
        )
        subj = f"/CN=Developer ID Application: Test ({TEAM})/OU={TEAM}/O=Test"
        _ssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key",
             "-out", f"{name}.csr", "-subj", subj, cwd=d)  # fmt: skip
        _ssl("x509", "-req", "-in", f"{name}.csr", "-CA", "root.pem",
             "-CAkey", "root.key", "-CAcreateserial", "-out", f"{name}.pem",
             "-days", "30", "-extfile", f"{name}.ext", cwd=d)  # fmt: skip
    return d


def _blob(magic: int, payload: bytes) -> bytes:
    return struct.pack(">II", magic, 8 + len(payload)) + payload


def _code_directory(code: bytes, requirements: bytes) -> bytes:
    page_log, n_special = 12, 2
    pages = [code[i : i + 4096] for i in range(0, len(code), 4096)]
    ident = b"test\0"
    hash_offset = 44 + len(ident) + 32 * n_special
    header = struct.pack(
        ">IIIIIIIIIBBBBI",
        0xFADE0C02, hash_offset + 32 * len(pages), 0x20001, 0,
        hash_offset, 44, n_special, len(pages), len(code),
        32, 2, 0, page_log, 0,
    )  # fmt: skip
    specials = hashlib.sha256(requirements).digest() + b"\0" * 32  # slots -2, -1
    return (
        header + ident + specials + b"".join(hashlib.sha256(p).digest() for p in pages)
    )


def _macho(chain: Path, signer: str = "dev", cms: bool = True) -> bytes:
    """A thin arm64 Mach-O, signed like codesign does: the load command
    reserves the signature's space first, the code directory hashes every
    byte before it, and the CMS signs the code directory."""
    dataoff, reserved = 8192 + 100, 16384
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 16, 0, 0)
    lc = struct.pack("<IIII", 0x1D, 16, dataoff, reserved)
    filler = (bytes(range(256)) * 40)[: dataoff - 48]
    code = header + lc + filler
    requirements = _blob(0xFADE0C01, struct.pack(">I", 0))
    cdir = _code_directory(code, requirements)
    if cms:
        (chain / "cd.bin").write_bytes(cdir)
        _ssl("cms", "-sign", "-binary", "-in", "cd.bin", "-signer", f"{signer}.pem",
             "-inkey", f"{signer}.key", "-certfile", "root.pem", "-outform", "DER",
             "-out", "cms.der", cwd=chain)  # fmt: skip
        wrapper = _blob(0xFADE0B01, (chain / "cms.der").read_bytes())
    else:
        wrapper = _blob(0xFADE0B01, b"")
    slots = [(0, cdir), (2, requirements), (0x10000, wrapper)]
    index, data, off = b"", b"", 12 + 8 * len(slots)
    for slot, blob in slots:
        index += struct.pack(">II", slot, off + len(data))
        data += blob
    sig = (
        struct.pack(">III", 0xFADE0CC0, 12 + len(index) + len(data), len(slots))
        + index
        + data
    )
    assert len(sig) <= reserved
    return code + sig + b"\0" * (reserved - len(sig))


def _verify(path, chain, team=TEAM):
    return _module().verify_file(path, team, chain / "root.pem")


def test_a_valid_signature_verifies(chain, tmp_path):
    f = tmp_path / "prog"
    f.write_bytes(_macho(chain))
    assert _verify(f, chain) == 1


def test_a_universal_binary_verifies_every_slice(chain, tmp_path):
    thin = _macho(chain)
    fat_header = struct.pack(">II", 0xCAFEBABE, 2)
    first = 4096
    second = first + ((len(thin) + 4095) // 4096) * 4096
    entries = struct.pack(">IIIII", 0x01000007, 3, first, len(thin), 12)
    entries += struct.pack(">IIIII", 0x0100000C, 0, second, len(thin), 12)
    fat = bytearray(second + len(thin))
    fat[: len(fat_header + entries)] = fat_header + entries
    fat[first : first + len(thin)] = thin
    fat[second:] = thin
    f = tmp_path / "fat"
    f.write_bytes(bytes(fat))
    assert _verify(f, chain) == 2


def test_a_changed_code_page_fails(chain, tmp_path):
    data = bytearray(_macho(chain))
    data[5000] ^= 0xFF
    f = tmp_path / "prog"
    f.write_bytes(bytes(data))
    with pytest.raises(_module().SignatureError, match="code page 1"):
        _verify(f, chain)


def test_another_team_fails(chain, tmp_path):
    f = tmp_path / "prog"
    f.write_bytes(_macho(chain))
    with pytest.raises(_module().SignatureError, match="someone else"):
        _verify(f, chain, team="OTHER12345")


def test_an_unknown_critical_extension_fails(chain, tmp_path):
    f = tmp_path / "prog"
    f.write_bytes(_macho(chain, signer="other"))
    with pytest.raises(_module().SignatureError, match="unknown critical extension"):
        _verify(f, chain)


def test_another_root_fails(chain, tmp_path):
    f = tmp_path / "prog"
    f.write_bytes(_macho(chain))
    with pytest.raises(_module().SignatureError, match="does not verify"):
        _module().verify_file(f, TEAM, REPO / "scripts" / "airgap-apple-root.pem")


def test_ad_hoc_and_unsigned_fail(chain, tmp_path):
    f = tmp_path / "prog"
    f.write_bytes(_macho(chain, cms=False))
    with pytest.raises(_module().SignatureError, match="ad-hoc"):
        _verify(f, chain)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 2, 0, 0, 0, 0)
    f.write_bytes(header + b"\0" * 64)
    with pytest.raises(_module().SignatureError, match="not signed"):
        _verify(f, chain)


def test_tree_counts_failures_skips_archives_and_needs_one_file(
    chain, tmp_path, capsys
):
    module = _module()
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "good").write_bytes(_macho(chain))
    bad = bytearray(_macho(chain))
    bad[100] ^= 1
    (tmp_path / "bin" / "bad").write_bytes(bytes(bad))
    (tmp_path / "bin" / "script").write_text("#!/bin/sh\n")
    archive = b"!<arch>\n" + b"\0" * 64
    fat = struct.pack(">IIIIIII", 0xCAFEBABE, 1, 0x0100000C, 0, 4096, len(archive), 12)
    (tmp_path / "bin" / "libx.a").write_bytes(fat + b"\0" * (4096 - len(fat)) + archive)
    (tmp_path / "bin" / "link").symlink_to("good")
    assert module.verify_tree([tmp_path / "bin"], TEAM, chain / "root.pem") == 1
    assert "1/2 Mach-O files" in capsys.readouterr().out
    (tmp_path / "empty").mkdir()
    assert module.verify_tree([tmp_path / "empty"], TEAM, chain / "root.pem") == 1


def test_cli_refuses_a_malformed_team():
    res = subprocess.run(
        ["python3", "-I", str(SCRIPT), "verify-tree", "--team", "x;rm", "/nonexistent"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 2


def test_pinned_root_is_apples():
    pem = (REPO / "scripts" / "airgap-apple-root.pem").read_text()
    der = subprocess.run(
        ["openssl", "x509", "-outform", "DER"],
        input=pem.encode(),
        capture_output=True,
        check=True,
    ).stdout
    assert (
        hashlib.sha256(der).hexdigest().upper()
        == "B0B1730ECBC7FF4505142C49F1295E6EDA6BCAED7E2C68C5BE91B5A11001F024"
    )
