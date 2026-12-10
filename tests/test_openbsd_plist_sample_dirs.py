# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Every @sample file in the OpenBSD PLIST has its directory sampled first.

pkg_add does not create a missing directory for an @sample file: the
3.16 lab install on OpenBSD 8.0 (2026-12-10) printed "File
/etc/openbao/openbao.hcl could not be installed: No such file or directory"
and left OpenBAO without its configuration.
"""

from pathlib import Path

PLIST = (
    Path(__file__).resolve().parent.parent / "installer" / "openbsd" / "pkg" / "PLIST"
)
# Directories that exist on every OpenBSD system.
BASE_DIRS = {"${SYSCONFDIR}", "/etc", "/var/db", "/var/log"}


def test_sample_files_have_their_directory_sampled_first():
    seen = set()
    missing = []
    for line in PLIST.read_text(encoding="utf-8").splitlines():
        if not line.startswith("@sample "):
            continue
        target = line.split(None, 1)[1].strip()
        if target.endswith("/"):
            seen.add(target.rstrip("/"))
            continue
        parent = target.rsplit("/", 1)[0]
        if parent not in BASE_DIRS and parent not in seen:
            missing.append(target)
    assert not missing, missing
