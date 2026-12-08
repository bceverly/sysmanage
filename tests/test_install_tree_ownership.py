# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Root owns what root runs (2026-12-08).

The packages that run the server as its own account used to give that
account the whole install tree, while root ran code from it (the OpenBAO
unseal helper on every start, the installers' Python steps on every
upgrade) and wrote the OpenBAO token into its /etc/sysmanage.  Code running
as the service could become root.  These checks keep the tree, its .venv
and /etc/sysmanage root's, and the service's writable places to the ones
it writes."""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# installer script -> (install tree, root's group there)
INSTALLERS = {
    "installer/ubuntu/debian/postinst": ("/opt/sysmanage", "root"),
    "installer/centos/sysmanage.spec": ("/opt/sysmanage", "root"),
    "installer/opensuse/sysmanage.spec": ("/opt/sysmanage", "root"),
    "installer/freebsd/post-install.sh": ("/usr/local/lib/sysmanage", "wheel"),
    "installer/netbsd/+INSTALL": ("/usr/pkg/lib/sysmanage", "wheel"),
}

# Every place the service account may be given.
SERVICE_WRITABLE = {
    "/var/lib/sysmanage",
    "/var/log/sysmanage",
    "/var/run/sysmanage",
    "/etc/sysmanage/certs",
}


@pytest.mark.parametrize("script", sorted(INSTALLERS))
def test_tree_and_etc_are_roots(script):
    text = (REPO / script).read_text(encoding="utf-8")
    tree, group = INSTALLERS[script]
    assert f"chown -R root:{group} {tree}\n" in text
    assert f"chmod -R go-w {tree}\n" in text
    assert "chown -R root:sysmanage /etc/sysmanage\n" in text
    assert "install -d -o sysmanage -g sysmanage -m 0750 /etc/sysmanage/certs" in text


@pytest.mark.parametrize("script", sorted(INSTALLERS))
def test_service_owns_only_what_it_writes(script):
    text = (REPO / script).read_text(encoding="utf-8")
    given = re.findall(r"chown (?:-R )?sysmanage:sysmanage (\S+)", text)
    assert given, script
    assert set(given) <= SERVICE_WRITABLE, set(given) - SERVICE_WRITABLE


@pytest.mark.parametrize(
    "script",
    ["installer/netbsd/+INSTALL", "installer/netbsd/sysmanage.rc"],
)
def test_venv_never_handed_to_the_service(script):
    text = (REPO / script).read_text(encoding="utf-8")
    assert not re.search(r"chown[^\n]*\.venv", text)


@pytest.mark.parametrize(
    "unit",
    [
        "installer/ubuntu/sysmanage.service",
        "installer/centos/sysmanage.service",
        "installer/opensuse/sysmanage.service",
    ],
)
def test_units_write_only_the_ca_in_etc(unit):
    line = next(
        l
        for l in (REPO / unit).read_text(encoding="utf-8").splitlines()
        if l.startswith("ReadWritePaths=")
    )
    paths = line.split("=", 1)[1].split()
    assert "-/etc/sysmanage/certs" in paths
    assert "/etc/sysmanage" not in paths


@pytest.mark.parametrize(
    "rc", ["installer/freebsd/sysmanage.rc", "installer/netbsd/sysmanage.rc"]
)
def test_bsd_logs_leave_the_tree(rc):
    text = (REPO / rc).read_text(encoding="utf-8")
    assert 'export SYSMANAGE_LOG_DIR="/var/log/sysmanage"' in text
