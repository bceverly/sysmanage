# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What the release-upgrade table offers (2026-12-20, production):

* netbsd (10.1, no pkgsrc sysupgrade) showed neither its targets nor a way
  forward: a host missing a tool that has a package gets the targets, and an
  install action through the ordinary package install;
* x13s (a Windows Insider host offered no feature update) had an enabled
  Upgrade button: Windows is offered only what its update scan lists, never
  an Insider flight, and the server refuses an upgrade with nothing offered.
"""

# pylint: disable=missing-function-docstring

import contextlib
import json
import uuid
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api.updates import release_upgrade_routes as routes
from backend.persistence import models
from backend.services import agent_capability_service as caps
from backend.services import release_upgrade_methods as methods
from backend.services import release_upgrade_service as service

NOW = datetime(2026, 12, 20, 12, 0)
MOD = "backend.api.updates.release_upgrade_routes"
NETBSD_MISSING = {
    "method": "netbsd-sysupgrade",
    "supported": False,
    "reason": "missing_tool",
    "tool": "sysupgrade (pkgsrc sysutils/sysupgrade)",
    "current": "10.1",
    "targets": ["10.2", "11.1"],
}
WINDOWS = {"method": "windows-feature-update", "supported": True,
           "current": "10.0.26320"}  # fmt: skip


def _report(section, commands=("os_release_upgrade", "install_packages"), **extra):
    data = {"schema_version": 1, "commands": list(commands),
            "release_upgrade": section, **extra}  # fmt: skip
    return json.dumps(caps.normalize_report(data))


def _host(db_session, section, platform="NetBSD", release="10.1", **extra):
    host = models.Host(
        id=uuid.uuid4(),
        fqdn=f"{platform.lower()}.example",
        active=True,
        approval_status="approved",
        platform=platform,
        platform_release=release,
        agent_capabilities=_report(section, **extra),
    )
    db_session.add(host)
    db_session.flush()
    return host


def _row(db_session, host, manager, shown):
    db_session.add(
        models.PackageUpdate(
            host_id=host.id,
            package_name="windows-feature-update",
            current_version="10.0.26320",
            available_version=shown,
            package_manager=manager,
            update_type="enhancement",
            discovered_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    db_session.flush()


# ------------------------------------------------------------ missing tool


def test_netbsd_without_sysupgrade_lists_every_target_and_the_package(db_session):
    host = _host(db_session, NETBSD_MISSING,
                 commands=("get_system_info", "install_packages"),
                 unavailable={"os_upgrade": "missing_tool"})  # fmt: skip
    answer = service.eligibility(host, ["10.2"])
    assert not answer["eligible"] and answer["reason"] == "missing_tool"
    assert answer["targets"] == ["10.2", "11.1"]
    assert answer["install_package"] == "sysupgrade"
    assert answer["nothing_offered"] is False


def test_no_install_action_without_a_known_package_or_package_installs(db_session):
    leapp = dict(NETBSD_MISSING, method="leapp", tool="leapp (ELevate)",
                 current="9.5", targets=["10"])  # fmt: skip
    host = _host(db_session, leapp, platform="Linux", release="Rocky 9.5")
    assert service.eligibility(host)["install_package"] is None
    cannot = _host(db_session, NETBSD_MISSING, commands=("get_system_info",))
    assert service.eligibility(cannot)["install_package"] is None
    present = _host(db_session, dict(NETBSD_MISSING, supported=True, reason=None))
    answer = service.eligibility(present)
    assert answer["eligible"] and answer["install_package"] is None
    assert answer["targets"] == ["10.2", "11.1"]


def test_tool_packages_name_only_methods_in_the_vocabulary():
    assert set(methods.TOOL_PACKAGES) <= set(methods.METHODS)
    assert methods.TOOL_PACKAGES[methods.NETBSD] == "sysupgrade"
    assert methods.OFFER_LISTED <= set(methods.METHODS)


# ----------------------------------------------------------------- Windows


@pytest.mark.parametrize("title, expected", [
    ("Windows 11, version 25H2", "25H2"),
    ("Feature update to Windows 11, version 24h2", "24H2"),
    ("Windows 11 Insider Preview 26320.1000 (ge_release)", None),
    ("Windows 11 build 26200.7462", "26200.7462"),
    ("Windows 11", None),
    (None, None),
])  # fmt: skip
def test_windows_target_from_a_feature_update_title(title, expected):
    assert methods.windows_target(title) == expected


def test_windows_with_no_feature_update_is_offered_nothing(db_session):
    host = _host(db_session, WINDOWS, platform="Windows", release="10.0.26320")
    answer = service.eligibility(host, service.detected_targets(db_session, host.id))
    assert answer["eligible"] and answer["targets"] == []
    assert answer["nothing_offered"] is True
    with pytest.raises(service.ReleaseUpgradeError) as refused:
        service.check_target(answer, None)
    assert refused.value.code == service.REASON_NOTHING_OFFERED


def test_an_insider_flight_is_never_offered(db_session):
    host = _host(db_session, WINDOWS, platform="Windows", release="10.0.26320")
    host.os_details = json.dumps({"windows_insider_channel": "Beta",
                                  "windows_manage_preview_builds": 1,
                                  "windows_preview_builds_policy": 1})  # fmt: skip
    _row(db_session, host, "windows-upgrade",
         "Windows 11 Insider Preview 26320.1000 (ge_release)")  # fmt: skip
    answer = service.eligibility(host, service.detected_targets(db_session, host.id))
    assert answer["targets"] == [] and answer["nothing_offered"] is True
    assert answer["windows_insider"]["channel"] == "Beta"
    assert answer["windows_insider"]["leaving_at_next_release"] is True


def test_a_listed_feature_update_is_the_target(db_session):
    host = _host(db_session, WINDOWS, platform="Windows", release="10.0.26100")
    _row(db_session, host, "windows-upgrade", "Windows 11, version 25H2")
    answer = service.eligibility(host, service.detected_targets(db_session, host.id))
    assert answer["targets"] == ["25H2"] and answer["nothing_offered"] is False
    assert service.check_target(answer, None) == "25H2"
    assert service.check_target(answer, "25H2") == "25H2"
    with pytest.raises(service.ReleaseUpgradeError):
        service.check_target(answer, "26H1")  # not what Windows Update offers


def test_a_windows_job_succeeds_on_any_new_build():
    job = SimpleNamespace(from_version="10.0.26100", to_version="25H2",
                          method="windows-feature-update")  # fmt: skip
    assert service._reached(job, "10.0.26200")  # pylint: disable=protected-access
    assert not service._reached(job, "10.0.26100")  # pylint: disable=protected-access


# ------------------------------------------------------------------ routes


class _Ctx:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_exc):
        return False


@contextlib.contextmanager
def _bound(db_session):
    with (
        patch(f"{MOD}.request_sessionmaker", return_value=lambda: _Ctx(db_session)),
        patch(f"{MOD}.load_user_on_main",
              return_value=SimpleNamespace(id=None, has_role=lambda _role: True)),
        patch(f"{MOD}.install_packages_operation") as install,
        patch(f"{MOD}.agent_capability_service.request_refresh") as refresh,
    ):  # fmt: skip
        install.return_value = SimpleNamespace(
            model_dump=lambda: {"success": True, "request_id": "r1"}
        )
        yield install, refresh


def test_install_tool_installs_the_servers_package_then_refreshes(db_session):
    host = _host(db_session, NETBSD_MISSING)
    with _bound(db_session) as (install, refresh):
        out = routes.install_release_upgrade_tool(str(host.id), current_user="a@x.com")
    assert out["package"] == "sysupgrade" and out["request_id"] == "r1"
    request = install.call_args.args[1]
    assert request.package_names == ["sysupgrade"]
    assert install.call_args.args[3] == "a@x.com"
    refresh.assert_called_once_with(db_session, host.id)


def test_install_tool_refuses_a_host_missing_nothing(db_session):
    host = _host(db_session, dict(NETBSD_MISSING, supported=True, reason=None))
    with (
        _bound(db_session) as (install, _refresh),
        pytest.raises(HTTPException) as refused,
    ):
        routes.install_release_upgrade_tool(str(host.id), current_user="a@x.com")
    assert refused.value.status_code == 409
    install.assert_not_called()


def test_install_tool_unknown_host_is_404(db_session):
    with _bound(db_session), pytest.raises(HTTPException) as refused:
        routes.install_release_upgrade_tool(str(uuid.uuid4()), current_user="a@x.com")
    assert refused.value.status_code == 404


def test_start_with_nothing_offered_is_refused(db_session):
    host = _host(db_session, WINDOWS, platform="Windows", release="10.0.26320")
    user = SimpleNamespace(id=None, has_role=lambda _role: True)
    with (
        patch(f"{MOD}.request_sessionmaker", return_value=lambda: _Ctx(db_session)),
        patch(f"{MOD}.load_user_on_main", return_value=user),
        pytest.raises(HTTPException) as refused,
    ):  # fmt: skip
        routes.start_release_upgrade(
            str(host.id), routes.ReleaseUpgradeStart(), current_user="a@x.com"
        )
    assert refused.value.status_code == 409
    assert db_session.query(models.ReleaseUpgradeJob).count() == 0


# ------------------------------------------------------------------ Ubuntu


def test_ubuntu_with_unknown_targets_is_not_called_up_to_date(db_session):
    # Production 2026-12-20: 24.04 hosts with an empty announcement file read
    # "Up to date"; until the meta-release file is read the tool decides.
    section = {"method": "do-release-upgrade", "supported": True,
               "current": "24.04", "targets": [], "targets_unknown": True}  # fmt: skip
    host = _host(db_session, section, platform="Linux", release="Ubuntu 24.04")
    answer = service.eligibility(host)
    assert answer["targets_unknown"] is True and answer["nothing_offered"] is False
    assert service.check_target(answer, None) is None
    known = _host(db_session, dict(section, targets_unknown=False),
                  platform="Linux", release="Ubuntu 24.04")  # fmt: skip
    assert service.eligibility(known)["nothing_offered"] is True


def test_ubuntu_scan_row_names_the_target(db_session):
    section = {"method": "do-release-upgrade", "supported": True, "current": "24.04"}
    host = _host(db_session, section, platform="Linux", release="Ubuntu 24.04")
    _row(db_session, host, "ubuntu-release", "26.04")
    answer = service.eligibility(host, service.detected_targets(db_session, host.id))
    assert answer["targets"] == ["26.04"] and answer["nothing_offered"] is False


def test_targets_unknown_is_only_ever_a_true_bool():
    section = methods.normalize_section(
        {"method": "do-release-upgrade", "supported": True, "targets_unknown": "yes"}
    )
    assert section["targets_unknown"] is False


def test_install_tool_checks_the_role_before_the_host(db_session):
    user = SimpleNamespace(id=None, has_role=lambda _role: False)
    with (
        patch(f"{MOD}.load_user_on_main", return_value=user),
        patch(f"{MOD}.request_sessionmaker") as sessions,
        pytest.raises(HTTPException) as refused,
    ):  # fmt: skip
        routes.install_release_upgrade_tool(str(uuid.uuid4()), current_user="a@x.com")
    assert refused.value.status_code == 403
    sessions.assert_not_called()
