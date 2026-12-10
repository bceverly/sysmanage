# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
SHA-256 pins for the OpenBAO release archives SysManage downloads.

The pins live in installer/openbao/bao-sha256.txt, copied from upstream's
per-OS checksum files for the pinned release.  scripts/install-openbao.py
checks every archive it downloads here before installing it, and
tests/test_openbao_pins.py checks the installers' own copies against the file.
"""

import hashlib
import os

_PINS_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "installer",
    "openbao",
    "bao-sha256.txt",
)


def load_pins(path=_PINS_FILE):
    """Return {archive file name: sha256} from the pinned checksum file."""
    pins = {}
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#"):
                digest, name = line.split()
                pins[name] = digest.lower()
    return pins


def digest_matches(file_path, filename, pins=None):
    """True when FILE_PATH's SHA-256 is the one pinned for FILENAME.

    The archive is installed as a privileged binary, so an archive with no
    pin, or one that does not match, is refused.
    """
    pins = load_pins() if pins is None else pins
    expected = pins.get(filename)
    if expected is None:
        print(f"Refusing {filename}: no SHA-256 is pinned for it in {_PINS_FILE}")
        return False
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != expected:
        print(
            f"Refusing {filename}: SHA-256 {actual} does not match "
            f"the pinned {expected}"
        )
        return False
    print(f"Verified SHA-256 of {filename}")
    return True
