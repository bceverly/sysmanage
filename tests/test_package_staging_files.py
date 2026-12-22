# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Every top-level file a package installs is copied into its build tree.

v3.16.1.25 (2026-12-22): debian/install and the CentOS spec started
shipping requirements-lock.txt, but the Makefile's staging copies did not
copy it, so the deb and every rpm build failed ("cannot stat
'requirements-lock.txt'").  The packaging files name what is installed; the
Makefile decides what reaches the build tree; this keeps them together.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")


def _top_level(names):
    """The names that are plain files at the repository root."""
    return sorted({n for n in names if "/" not in n and (ROOT / n).is_file()})


# Written inside the build tree by debian/rules (scripts/
# update-requirements-prod.py), so never copied in.
DEB_GENERATED = {"requirements-prod.txt"}


def _deb_files():
    lines = (ROOT / "installer/ubuntu/debian/install").read_text(encoding="utf-8")
    names = _top_level(line.split()[0] for line in lines.splitlines() if line.strip())
    return [n for n in names if n not in DEB_GENERATED]


def test_the_generated_file_is_still_generated():
    rules = (ROOT / "installer/ubuntu/debian/rules").read_text(encoding="utf-8")
    assert "scripts/update-requirements-prod.py" in rules


def _rpm_files():
    spec = (ROOT / "installer/centos/sysmanage.spec").read_text(encoding="utf-8")
    return _top_level(
        re.findall(r"^install -m \d+ (\S+) %\{buildroot\}", spec, re.MULTILINE)
    )


def _target(name):
    """The recipe of one Makefile target (up to the next target)."""
    match = re.search(
        rf"^{re.escape(name)}:.*?\n(.*?)(?=^[A-Za-z0-9_.-]+:)", MAKEFILE, re.M | re.S
    )
    assert match, f"no {name} target in the Makefile"
    return match.group(1)


def _staging_blocks():
    """Every rpm source-tarball staging copy: the blocks that copy
    requirements-prod.txt into a tarball directory."""
    return [
        line_no
        for line_no, line in enumerate(MAKEFILE.splitlines(), 1)
        if re.search(r'cp "?(\$\$WORKSPACE/)?requirements-prod\.txt"? "?\$\$TAR_', line)
        or re.search(
            r'cp "\$\$WORKSPACE/requirements-prod\.txt" "/tmp/\$\$TAR_NAME/"', line
        )
    ]


def _copies(text, name):
    return re.search(rf'cp "?(\$\$WORKSPACE/)?{re.escape(name)}"? ', text) is not None


def test_the_deb_build_tree_has_every_file_debian_install_names():
    recipe = _target("installer-deb")
    missing = [n for n in _deb_files() if not _copies(recipe, n)]
    assert not missing, (
        f"debian/install ships {missing} but installer-deb never copies them "
        'into $$BUILD_DIR: add `cp NAME "$$BUILD_DIR/"` beside requirements.txt'
    )


def test_every_rpm_source_tarball_has_every_file_the_spec_installs():
    lines = MAKEFILE.splitlines()
    blocks = _staging_blocks()
    assert len(blocks) >= 3, blocks  # rpm-centos, its sibling, OBS, COPR
    for line_no in blocks:
        window = "\n".join(lines[line_no - 15 : line_no + 15])
        missing = [n for n in _rpm_files() if not _copies(window, n)]
        assert not missing, (
            f"Makefile line {line_no}: the source tarball lacks {missing}, which "
            "installer/centos/sysmanage.spec installs: copy them beside "
            "requirements-prod.txt"
        )


def test_the_lock_is_among_them():
    """The file that broke v3.16.1.25 is checked by the tests above."""
    assert "requirements-lock.txt" in _deb_files()
    assert "requirements-lock.txt" in _rpm_files()
