#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Apple code signatures of Mach-O files, checked on the Linux build host
(ROADMAP 28.35, 2026-12-27): the air-gap media's macOS PostgreSQL
(EnterpriseDB's binaries zip) is held to its pinned SHA-256 and SHA-512 AND
every program and library in it to a valid Developer ID signature by the
expected team, as the Windows zip is to EnterpriseDB's Authenticode
signature (scripts/airgap_authenticode.sh).

For every slice of every Mach-O file (universal or thin):
  * the code directory (SHA-256 only) hashes every page of the code up to its
    code limit, and the requirements / entitlements blobs it names;
  * the CMS signature over the code directory verifies, with OpenSSL, to the
    pinned Apple Root CA (scripts/airgap-apple-root.pem), at the signature's
    own signing time (a Developer ID certificate expires after five years;
    its signatures stay valid);
  * the signing certificate is a Developer ID Application certificate whose
    team (OU and UID) is the one asked for.
The Mac checks the same files again with codesign before running them
(installer/airgap-bundle macOS install.sh).

  airgap_macho_sign.py verify-tree --team 26QKX55P9K [--root PEM] DIR...

Exit 0 when every Mach-O under the folders verifies (and there is at least
one), 1 otherwise; one line per failure.
"""

import argparse
import calendar
import hashlib
import os
import re
import struct
import subprocess  # nosec B404 - runs openssl with fixed arguments
import sys
import tempfile
import time
from pathlib import Path

ROOT_PEM = Path(__file__).resolve().parent / "airgap-apple-root.pem"

FAT_MAGIC = 0xCAFEBABE
MH_MAGIC_64 = 0xFEEDFACF
LC_CODE_SIGNATURE = 0x1D
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSMAGIC_BLOBWRAPPER = 0xFADE0B01
CSSLOT_CODEDIRECTORY = 0
CSSLOT_SIGNATURESLOT = 0x10000
CS_HASHTYPE_SHA256 = 2
# Special slots a standalone program or library can carry, by number; the
# code directory holds their hash at hashOffset - number * hashSize.
SPECIAL_SLOTS = (2, 5, 7)  # requirements, entitlements, DER entitlements
# Apple's marker of a Developer ID Application certificate (critical).
DEVELOPER_ID_APPLICATION = "1.2.840.113635.100.6.1.13"
# Basic constraints, key usage, extended key usage, and that marker.
ALLOWED_CRITICAL = {"2.5.29.19", "2.5.29.15", "2.5.29.37", DEVELOPER_ID_APPLICATION}


class SignatureError(Exception):
    """A Mach-O file whose signature does not verify."""


def is_macho(data: bytes) -> bool:
    if len(data) < 8:
        return False
    if struct.unpack(">I", data[:4])[0] == FAT_MAGIC:
        # Java class files share the magic; their second word is a version.
        return 0 < struct.unpack(">I", data[4:8])[0] < 20
    return struct.unpack("<I", data[:4])[0] == MH_MAGIC_64


def slices(data: bytes):
    """Each architecture's bytes of a universal or thin 64-bit Mach-O."""
    if struct.unpack(">I", data[:4])[0] == FAT_MAGIC:
        count = struct.unpack(">I", data[4:8])[0]
        for i in range(count):
            _cpu, _sub, off, size, _align = struct.unpack(
                ">IIIII", data[8 + 20 * i : 28 + 20 * i]
            )
            yield data[off : off + size]
        return
    yield data


def superblob(macho: bytes) -> bytes:
    """The embedded signature (LC_CODE_SIGNATURE's data) of one slice."""
    if struct.unpack("<I", macho[:4])[0] != MH_MAGIC_64:
        raise SignatureError("not a 64-bit Mach-O slice")
    ncmds = struct.unpack("<I", macho[16:20])[0]
    off = 32
    for _ in range(ncmds):
        cmd, size = struct.unpack("<II", macho[off : off + 8])
        if cmd == LC_CODE_SIGNATURE:
            dataoff, datasize = struct.unpack("<II", macho[off + 8 : off + 16])
            return macho[dataoff : dataoff + datasize]
        off += size
    raise SignatureError("not signed (no LC_CODE_SIGNATURE)")


def blobs(blob: bytes) -> dict:
    """The superblob's blobs by slot type, each with its own header."""
    magic, _length, count = struct.unpack(">III", blob[:12])
    if magic != CSMAGIC_EMBEDDED_SIGNATURE:
        raise SignatureError("no embedded signature superblob")
    out = {}
    for i in range(count):
        slot, off = struct.unpack(">II", blob[12 + 8 * i : 20 + 8 * i])
        length = struct.unpack(">I", blob[off + 4 : off + 8])[0]
        out[slot] = blob[off : off + length]
    return out


def check_code_directory(cdir: bytes, macho: bytes, found: dict) -> None:
    """Every page hash and special-slot hash of a SHA-256 code directory."""
    if struct.unpack(">I", cdir[:4])[0] != CSMAGIC_CODEDIRECTORY:
        raise SignatureError("slot 0 is not a code directory")
    hash_offset, _ident, n_special, n_code, code_limit = struct.unpack(
        ">IIIII", cdir[16:36]
    )
    hash_size, hash_type, _platform, page_log = cdir[36], cdir[37], cdir[38], cdir[39]
    if hash_type != CS_HASHTYPE_SHA256 or hash_size != 32:
        raise SignatureError(f"code directory hash type {hash_type} is not SHA-256")
    page = 1 << page_log if page_log else code_limit
    for i in range(n_code):
        want = cdir[hash_offset + 32 * i : hash_offset + 32 * (i + 1)]
        chunk = macho[i * page : min((i + 1) * page, code_limit)]
        if hashlib.sha256(chunk).digest() != want:
            raise SignatureError(f"code page {i} does not match its hash")
    for slot in SPECIAL_SLOTS:
        if slot > n_special or slot not in found:
            continue
        want = cdir[hash_offset - 32 * slot : hash_offset - 32 * (slot - 1)]
        if hashlib.sha256(found[slot]).digest() != want:
            raise SignatureError(f"special slot {slot} does not match its hash")


def _openssl(args, **kwargs):
    return subprocess.run(  # nosec B603 B607 - fixed openssl arguments
        ["openssl", *args], capture_output=True, text=True, check=False, **kwargs
    )


def signing_time(cms_der: Path) -> int:
    """The CMS signingTime attribute, as seconds since the epoch."""
    out = _openssl(["cms", "-cmsout", "-print", "-inform", "DER", "-in", str(cms_der)])
    match = re.search(
        r"signingTime.*?(?:UTCTIME|GENERALIZEDTIME):(\w{3} +\d+ [\d:]+ \d{4}) GMT",
        out.stdout,
        re.S,
    )
    if not match:
        raise SignatureError("the signature carries no signing time")
    return calendar.timegm(time.strptime(match.group(1), "%b %d %H:%M:%S %Y"))


def check_cms(cdir: bytes, wrapper: bytes, team: str, root: Path) -> None:
    """The CMS signature over the code directory, to the pinned root, by
    a Developer ID Application certificate of the team."""
    if struct.unpack(">I", wrapper[:4])[0] != CSMAGIC_BLOBWRAPPER or len(wrapper) <= 8:
        raise SignatureError("no CMS signature (ad-hoc signed)")
    with tempfile.TemporaryDirectory() as work:
        cms, content, signer = (
            Path(work) / n for n in ("cms.der", "cd.bin", "signer.pem")
        )
        cms.write_bytes(wrapper[8:])
        content.write_bytes(cdir)
        # -ignore_critical: Apple marks its Developer ID extension critical,
        # which OpenSSL does not know; check_critical_extensions then allows
        # that one and the standard ones, nothing else.
        res = _openssl([
            "cms", "-verify", "-inform", "DER", "-in", str(cms), "-binary",
            "-content", str(content), "-CAfile", str(root), "-purpose", "any",
            "-ignore_critical", "-attime", str(signing_time(cms)),
            "-signer", str(signer), "-out", os.devnull,
        ])  # fmt: skip
        if res.returncode != 0:
            raise SignatureError(
                f"CMS signature does not verify: {res.stderr.strip()[:200]}"
            )
        certs = _openssl(
            ["pkcs7", "-inform", "DER", "-in", str(cms), "-print_certs"]
        ).stdout
        check_signer(signer.read_bytes(), team)
    check_critical_extensions(certs.encode())


def check_signer(pem: bytes, team: str) -> None:
    """A Developer ID Application certificate of the team, for code signing."""
    from cryptography import x509  # pylint: disable=import-outside-toplevel
    from cryptography.x509.oid import (
        ExtendedKeyUsageOID,
        NameOID,
    )  # pylint: disable=import-outside-toplevel

    cert = x509.load_pem_x509_certificate(pem)
    units = {
        a.value
        for a in cert.subject.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
    }
    names = [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    if team not in units or not any(
        str(n).startswith("Developer ID Application:") for n in names
    ):
        raise SignatureError(f"signed by someone else: {cert.subject.rfc4514_string()}")
    try:
        usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound as error:
        raise SignatureError(
            "the signing certificate has no extended key usage"
        ) from error
    if ExtendedKeyUsageOID.CODE_SIGNING not in usage:
        raise SignatureError("the signing certificate is not for code signing")
    oids = {ext.oid.dotted_string for ext in cert.extensions}
    if DEVELOPER_ID_APPLICATION not in oids:
        raise SignatureError(
            "the signing certificate is not a Developer ID Application certificate"
        )


def check_critical_extensions(pems: bytes) -> None:
    """No certificate of the signature has a critical extension other than
    the standard ones and Apple's Developer ID marker."""
    from cryptography import x509  # pylint: disable=import-outside-toplevel

    for cert in x509.load_pem_x509_certificates(pems):
        for ext in cert.extensions:
            if ext.critical and ext.oid.dotted_string not in ALLOWED_CRITICAL:
                raise SignatureError(
                    f"{cert.subject.rfc4514_string()}: unknown critical extension {ext.oid.dotted_string}"
                )


def verify_file(path: Path, team: str, root: Path = ROOT_PEM) -> int:
    """Raise SignatureError unless every slice verifies; the slice count."""
    data = path.read_bytes()
    count = 0
    for macho in slices(data):
        found = blobs(superblob(macho))
        cdir = found.get(CSSLOT_CODEDIRECTORY)
        if cdir is None:
            raise SignatureError("no code directory")
        check_code_directory(cdir, macho, found)
        check_cms(cdir, found.get(CSSLOT_SIGNATURESLOT, b""), team, root)
        count += 1
    return count


def is_static_archive(data: bytes) -> bool:
    """A universal static library (lipo'd ar archives): link-time input,
    never run, and not signable."""
    return all(s[:8] == b"!<arch>\n" for s in slices(data))


def is_signable_macho(path: Path) -> bool:
    """A regular file (not a symlink) holding a Mach-O program or library,
    not a static archive."""
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as handle:
        head = handle.read(8)
    return is_macho(head) and not is_static_archive(path.read_bytes())


def macho_files(folders):
    """Every Mach-O program or library under the folders (no symlinks, no
    static archives)."""
    for folder in folders:
        for dirpath, _dirs, files in os.walk(folder):
            for name in sorted(files):
                if is_signable_macho(Path(dirpath) / name):
                    yield Path(dirpath) / name


def verify_tree(folders, team: str, root: Path = ROOT_PEM) -> int:
    """Number of failures (a tree with no Mach-O at all counts as one)."""
    checked = failures = 0
    for path in macho_files(folders):
        checked += 1
        try:
            verify_file(path, team, root)
        except (SignatureError, struct.error, IndexError) as error:
            failures += 1
            print(f"[macho-sign] {path}: {error}", file=sys.stderr)
    if checked == 0:
        print("[macho-sign] no Mach-O file to check", file=sys.stderr)
        return 1
    print(
        f"[macho-sign] {checked - failures}/{checked} Mach-O files signed by team {team}"
    )
    return failures


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    tree = sub.add_parser("verify-tree")
    tree.add_argument("--team", required=True)
    tree.add_argument("--root", type=Path, default=ROOT_PEM)
    tree.add_argument("folders", nargs="+")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Z0-9]{10}", args.team):
        parser.error("--team must be a 10-character Apple team ID")
    return 1 if verify_tree(args.folders, args.team, args.root) else 0


if __name__ == "__main__":
    sys.exit(main())
