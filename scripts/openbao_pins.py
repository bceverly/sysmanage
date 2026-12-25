# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
SHA-256 and SHA-512 pins for the OpenBAO release archives SysManage downloads.

The SHA-256 pins live in installer/openbao/bao-sha256.txt, copied from
upstream's per-OS checksum files for the pinned release.  Upstream publishes no
SHA-512, so installer/openbao/bao-sha512.txt holds our own, computed from the
bytes that matched the upstream SHA-256 (ROADMAP 28.28).  scripts/install-
openbao.py checks every archive it downloads against both before installing
it, and tests/test_openbao_pins.py checks the installers' own copies against
the files.
"""

import hashlib
import os

_PINS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "installer",
    "openbao",
)
_PINS_FILE = os.path.join(_PINS_DIR, "bao-sha256.txt")
_PINS_FILE_512 = os.path.join(_PINS_DIR, "bao-sha512.txt")


def load_pins(path=_PINS_FILE):
    """Return {archive file name: digest} from a pinned checksum file."""
    pins = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#"):
                digest, name = line.split()
                pins[name] = digest.lower()
    return pins


def _file_digest(file_path, algorithm):
    digest = hashlib.new(algorithm)
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _matches(file_path, filename, pins, algorithm, label):
    expected = pins.get(filename)
    if expected is None:
        print(f"Refusing {filename}: no {label} is pinned for it")
        return False
    actual = _file_digest(file_path, algorithm)
    if actual != expected:
        print(
            f"Refusing {filename}: {label} {actual} does not match "
            f"the pinned {expected}"
        )
        return False
    return True


def digest_matches(file_path, filename, pins=None, pins512=None):
    """True when FILE_PATH's SHA-256 AND SHA-512 are the ones pinned for FILENAME.

    The archive is installed as a privileged binary, so an archive with no
    pin, or one that does not match either, is refused.
    """
    pins = load_pins() if pins is None else pins
    pins512 = load_pins(_PINS_FILE_512) if pins512 is None else pins512
    if not _matches(file_path, filename, pins, "sha256", "SHA-256"):
        return False
    if not _matches(file_path, filename, pins512, "sha512", "SHA-512"):
        return False
    print(f"Verified SHA-256 and SHA-512 of {filename}")
    return True
