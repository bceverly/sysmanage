# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A hostile bundle cannot write outside the staging folder (ROADMAP 28.14,
"Verification on the customer's server": tar extraction safe against ``..``,
absolute paths, symlinks and hard links).  Each bundle is otherwise genuine
and validly signed; extraction runs before the signature check, so the
archive itself is the attack.  After each refusal nothing exists outside the
modules folder and the installed engine is unchanged."""

import io
import os
import tarfile

import pytest

from tests.test_engine_floor_bundles import (  # noqa: F401  # pylint: disable=unused-import
    _bundle,
    _install,
    _installed,
    _live,
    key,  # pytest fixture, used by name
    loader,  # pytest fixture, used by name
)


def _with_member(bundle: str, out: str, info: tarfile.TarInfo, payload=b"x") -> str:
    """``bundle`` with one extra member appended FIRST, so it is extracted
    before anything legitimate."""
    with tarfile.open(bundle, "r:gz") as src, tarfile.open(out, "w:gz") as dst:
        if info.isreg():
            info.size = len(payload)
            dst.addfile(info, io.BytesIO(payload))
        else:
            dst.addfile(info)
        for member in src.getmembers():
            dst.addfile(member, src.extractfile(member))
    return out


def _reg(name):
    return tarfile.TarInfo(name)


def _link(name, target, kind):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info


@pytest.mark.parametrize(
    "label,member",
    [
        ("parent", lambda outside: _reg("../" + os.path.basename(outside))),
        ("absolute", _reg),
        ("symlink", lambda outside: _link("evil", outside, tarfile.SYMTYPE)),
        (
            "relative_symlink",
            lambda outside: _link(
                "evil", "../../" + os.path.basename(outside), tarfile.SYMTYPE
            ),
        ),
        ("hardlink", lambda outside: _link("evil", outside, tarfile.LNKTYPE)),
    ],
)
def test_a_member_escaping_the_staging_folder_is_refused(
    label, member, loader, tmp_path, key
):
    _installed(loader, tmp_path, key, "2.0.64")
    outside = str(tmp_path / f"pwned-{label}")
    hostile = _with_member(
        _bundle(tmp_path, key, "2.0.65"),
        str(tmp_path / f"hostile-{label}.tar.gz"),
        member(outside),
    )

    assert _install(loader, hostile) is None
    assert not os.path.lexists(outside)
    assert _live(loader) == b"\x7fELF engine 2.0.64"
    leftovers = [n for n in os.listdir(loader._get_modules_path()) if ".incoming." in n]
    assert leftovers == []
