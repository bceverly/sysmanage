# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBSD server package: the config is created safely and the server starts.

Found on a real OpenBSD 8.0 install (2026-12-10): pkg_add's @sample put the
example sysmanage.yaml in /etc at 0644 with its CHANGE_ME secrets, so rc_pre's
first-start branch (0600 + install_secrets) never ran; and rc_pre refused
every start because it looked for a postgresql:// URL the config never holds.
"""

import re
from pathlib import Path

OPENBSD = Path(__file__).resolve().parents[1] / "installer" / "openbsd"


def test_the_package_does_not_sample_the_server_config():
    plist = (OPENBSD / "pkg" / "PLIST").read_text(encoding="utf-8")
    assert "@sample ${SYSCONFDIR}/sysmanage.yaml" not in plist
    assert "share/examples/sysmanage/sysmanage.yaml" in plist


def test_rc_pre_creates_the_config_privately_with_install_secrets():
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    assert "chmod 0600 ${SYSMANAGE_CONFIG}" in rc
    assert "backend.config.install_secrets" in rc


def test_rc_pre_checks_the_database_block_the_config_really_has():
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    assert not re.search(r'grep -q "postgresql://"', rc)
    assert "^(registry|database):" in rc
    example = (OPENBSD.parents[1] / "sysmanage.yaml.example").read_text(
        encoding="utf-8"
    )
    assert re.search(r"^(registry|database):", example, re.M)


def test_rc_pre_puts_the_x_libraries_in_the_linker_cache():
    """X sets unpacked after boot are not in ld.so's cache until the next
    boot; Pillow then fails to load libxcb and the server dies on import
    (OpenBSD 7.9 lab, 2026-12-10).  rc_pre adds the directory first."""
    rc = (OPENBSD / "files" / "sysmanage.rc").read_text(encoding="utf-8")
    pre = rc.split("rc_pre() {", 1)[1].split("\n}\n", 1)[0]
    assert "ldconfig -m /usr/X11R6/lib" in pre
    assert pre.index("ldconfig -m") < pre.index("sysmanage_pq_write")
