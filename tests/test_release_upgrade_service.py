# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Release upgrades for every OS the agent can upgrade (ROADMAP 28.16, G24 /
E20): the shared method vocabulary, eligibility from the agent's report (and
from the resolver for older agents), starting a job, and the agent's result.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import ast
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.persistence import models
from backend.services import agent_capability_service as caps
from backend.services import os_family
from backend.services import release_upgrade_methods as methods
from backend.services import release_upgrade_service as service

# Pinned: sysmanage-agent pins the same tuples
# (tests/test_release_upgrade_probe.py).  Change both together.
EXPECTED_METHODS = (
    "do-release-upgrade",
    "debian-full-upgrade",
    "dnf-system-upgrade",
    "leapp",
    "dnf-releasever",
    "zypper-dup",
    "zypper-dup-releasever",
    "zypper-migration",
    "apk-branch",
    "freebsd-update",
    "openbsd-sysupgrade",
    "netbsd-sysupgrade",
    "macos-startosinstall",
    "windows-feature-update",
)
EXPECTED_REASONS = (
    "rolling_release",
    "no_in_place_upgrade",
    "needs_volume_owner",
    "windows_server",
    "missing_tool",
    "unsupported_os",
)
NOW = datetime(2026, 12, 13, 12, 0)
AGENT_REPO = Path(__file__).resolve().parents[2] / "sysmanage-agent"
AGENT_METHODS = AGENT_REPO / "src/sysmanage_agent/operations/release_upgrade.py"
AGENT_PROBE = AGENT_REPO / "src/sysmanage_agent/operations/release_upgrade_probe.py"


# --------------------------------------------------------------- vocabulary


def test_vocabulary_is_pinned():
    assert methods.METHODS == EXPECTED_METHODS
    assert methods.REASONS == EXPECTED_REASONS
    assert set(methods.ROW_METHODS.values()) <= set(methods.METHODS)
    assert methods.NEEDS_TARGET <= set(methods.METHODS)


def _agent_constants(path):
    """Module-level ``NAME = "text"`` assignments of an agent file."""
    found = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    found[target.id] = node.value.value
    return found


@pytest.mark.skipif(
    not AGENT_METHODS.exists(), reason="the agent checkout is not beside this one"
)
def test_vocabulary_matches_the_agent_checkout():
    """With both repositories side by side, the agent's names are ours."""
    agent = _agent_constants(AGENT_METHODS)
    agent.update(
        _agent_constants(AGENT_METHODS.with_name("release_upgrade_platforms.py"))
    )
    tree = ast.parse(AGENT_METHODS.read_text(encoding="utf-8"))
    names = next(
        node.value.elts
        for node in tree.body
        if isinstance(node, ast.Assign)
        and getattr(node.targets[0], "id", "") == "METHODS"
    )
    resolved = []
    for name in names:
        key = name.attr if isinstance(name, ast.Attribute) else name.id
        resolved.append(agent[key])
    assert tuple(resolved) == methods.METHODS
    probe = _agent_constants(AGENT_PROBE)
    agent_reasons = {v for k, v in probe.items() if k.startswith("REASON_")}
    assert agent_reasons == set(methods.REASONS)


# ------------------------------------------------------- resolver fallback


@pytest.mark.parametrize(
    "fields, method",
    [
        ({"platform": "Linux", "platform_release": "Ubuntu 24.04"}, methods.UBUNTU),
        ({"platform": "Linux", "platform_release": "Debian GNU/Linux 12"},
         methods.DEBIAN),
        ({"platform": "Linux", "platform_release": "Red Hat Enterprise 9.4"},
         methods.LEAPP),
        ({"platform": "Linux", "platform_release": "Rocky 9.5"}, methods.LEAPP),
        ({"platform": "Linux", "platform_release": "Oracle 9.4"}, methods.LEAPP),
        ({"platform": "Linux", "platform_release": "Fedora 42"}, methods.FEDORA),
        ({"platform": "Linux", "platform_release": "Amazon 2023"}, methods.AMAZON),
        ({"platform": "Linux", "platform_release": "SLES 15.6"}, methods.SLES),
        ({"platform": "Linux", "platform_release": "openSUSE Leap 15.6"},
         methods.LEAP),
        ({"platform": "Linux", "platform_release": "openSUSE Tumbleweed 20261201"},
         methods.TUMBLEWEED),
        ({"platform": "Linux", "platform_release": "Alpine 3.21.2"}, methods.ALPINE),
        ({"platform": "FreeBSD", "platform_release": "14.3-RELEASE"},
         methods.FREEBSD),
        ({"platform": "OpenBSD", "platform_release": "7.9"}, methods.OPENBSD),
        ({"platform": "NetBSD", "platform_release": "10.1"}, methods.NETBSD),
        ({"platform": "macOS", "platform_release": "15.5"}, methods.MACOS),
        ({"platform": "Windows", "platform_release": "11"}, methods.WINDOWS),
        ({"platform": "Linux", "platform_release": "6.12.1-arch1-1"}, None),
    ],
)  # fmt: skip
def test_expected_method_per_family(fields, method):
    assert methods.expected_method(os_family.resolve(fields)) == method


def test_version_from_row():
    assert methods.version_from_row("Fedora 43") == "43"
    assert methods.version_from_row("openSUSE 16.0") == "16.0"
    assert methods.version_from_row("Current") is None


# ----------------------------------------------------------- normalization


def test_section_is_sanitized():
    section = methods.normalize_section(
        {
            "method": "leapp",
            "supported": True,
            "reason": None,
            "current": "9.5",
            "targets": ["10", "1; rm -rf /", 7],
            "last_result": {"status": "succeeded", "job_id": "j" * 99},
        }
    )
    assert section["targets"] == ["10"] and section["needs_target"] is False
    assert len(section["last_result"]["job_id"]) == 64
    bogus = methods.normalize_section({"method": "rm -rf", "supported": True})
    assert bogus["method"] is None and bogus["supported"] is False
    assert bogus["reason"] == "unsupported_os"
    assert methods.normalize_section("nope") is None


def test_capability_report_keeps_the_section():
    report = caps.normalize_report(
        {
            "schema_version": 1,
            "commands": ["os_release_upgrade"],
            "release_upgrade": {"method": "netbsd-sysupgrade", "supported": True},
        }
    )
    assert report["release_upgrade"]["method"] == "netbsd-sysupgrade"
    assert report["release_upgrade"]["needs_target"] is True


# -------------------------------------------------------------- eligibility


def _report(section=None, commands=("os_release_upgrade",), **extra):
    data = {"schema_version": 1, "commands": list(commands), **extra}
    if section is not None:
        data["release_upgrade"] = section
    return json.dumps(caps.normalize_report(data))


def _host(release="Rocky 9.5", platform="Linux", report=None, **extra):
    return SimpleNamespace(
        id="11111111-1111-4111-8111-111111111111",
        fqdn="h.example",
        platform=platform,
        platform_release=release,
        os_details=None,
        agent_capabilities=report,
        is_image_mode=False,
        **extra,
    )


def test_agent_section_decides():
    host = _host(report=_report({"method": "leapp", "supported": True,
                                 "current": "9.5", "targets": ["10"]}))  # fmt: skip
    answer = service.eligibility(host, ["10", "10.1"])
    assert answer["eligible"] and answer["method"] == "leapp"
    assert answer["targets"] == ["10", "10.1"] and answer["source"] == "agent"


def test_netbsd_offered_only_with_sysupgrade():
    missing = _host(
        "10.1",
        "NetBSD",
        _report(
            {"method": "netbsd-sysupgrade", "supported": False,
             "reason": "missing_tool", "tool": "sysupgrade (pkgsrc)"},
            commands=("get_system_info",),
            unavailable={"os_upgrade": "missing_tool"},
        ),
    )  # fmt: skip
    answer = service.eligibility(missing)
    assert not answer["eligible"] and answer["reason"] == "missing_tool"
    assert answer["tool"] == "sysupgrade (pkgsrc)"
    present = _host("10.1", "NetBSD", _report({"method": "netbsd-sysupgrade",
                                               "supported": True}))  # fmt: skip
    assert service.eligibility(present)["eligible"]


def test_command_gate_wins_and_names_its_reason():
    host = _host(
        "6.12.1-arch1-1",
        report=_report(
            commands=("get_system_info",),
            not_applicable={"os_upgrade": "rolling_release"},
        ),
    )
    answer = service.eligibility(host)
    assert answer["reason"] == "rolling_release" and not answer["eligible"]
    unprivileged = _host(report=_report(commands=("get_system_info",),
                                        privilege={"mode": "none"}))  # fmt: skip
    assert service.eligibility(unprivileged)["reason"] == "not_privileged"


def test_older_agent_falls_back_to_the_resolver():
    ubuntu = service.eligibility(_host("Ubuntu 24.04"))
    assert ubuntu["eligible"] and ubuntu["source"] == "server"
    debian = service.eligibility(_host("Debian GNU/Linux 12"))
    assert (
        debian["reason"] == "agent_outdated"
        and debian["method"] == "debian-full-upgrade"
    )
    arch = service.eligibility(_host("6.12.1-arch1-1"))
    assert arch["reason"] == "rolling_release"


def test_image_mode_is_refused():
    host = _host(report=_report({"method": "leapp", "supported": True}))
    host.is_image_mode = True
    assert service.eligibility(host)["reason"] == "image_mode"


def test_target_rules():
    answer = {"needs_target": True, "targets": ["13"]}
    assert service.check_target(answer, None) == "13"
    assert service.check_target(answer, "14") == "14"
    with pytest.raises(service.ReleaseUpgradeError) as refused:
        service.check_target({"needs_target": True, "targets": []}, None)
    assert refused.value.code == "needs_target"
    with pytest.raises(service.ReleaseUpgradeError):
        service.check_target(answer, "1;2 x")
    assert service.check_target({"needs_target": False}, None) is None


def test_only_a_newer_release_is_offered_or_started():
    # 2026-12-20: never a downgrade or the running release.
    answer = {"needs_target": True, "targets": ["13"], "current": "12"}
    with pytest.raises(service.ReleaseUpgradeError) as refused:
        service.check_target(answer, "12")
    assert refused.value.code == service.REASON_NOT_NEWER
    with pytest.raises(service.ReleaseUpgradeError):
        service.check_target({"needs_target": False, "current": "26.04"}, "24.04")
    assert (
        service.check_target({"needs_target": False, "current": "24.04"}, "26.04")
        == "26.04"
    )
    assert service.is_newer("26.04 LTS", "24.04") and not service.is_newer(
        "26.04", "26.04"
    )
    assert service.is_newer("14.3", "14.2-RELEASE-p3") and not service.is_newer(
        "x", "12"
    )
    assert service.is_newer("13", None)  # nothing to compare against


def test_eligibility_drops_targets_that_are_not_newer():
    host = SimpleNamespace(
        id="h",
        fqdn="u.example",
        platform="Linux",
        platform_release="Ubuntu 26.04",
        is_image_mode=False,
    )
    report = {
        "release_upgrade": {
            "method": "do-release-upgrade",
            "supported": True,
            "current": "26.04",
            "targets": ["24.04", "26.04", "26.10"],
        }
    }
    with patch.object(service, "get_capability_report", return_value=report):
        answer = service.eligibility(host, detected=["25.10"])
    assert answer["targets"] == ["26.10"]


# ------------------------------------------------------ jobs and results


def _db_host(db_session, report, release="Debian GNU/Linux 12"):
    host = models.Host(
        fqdn="deb.example",
        active=True,
        approval_status="approved",
        platform="Linux",
        platform_release=release,
        agent_capabilities=report,
    )
    db_session.add(host)
    db_session.flush()
    return host


def test_start_records_a_job_and_queues_the_command(db_session):
    host = _db_host(db_session, _report({"method": "debian-full-upgrade",
                                         "supported": True, "current": "12",
                                         "targets": ["13"]}))  # fmt: skip
    queue = MagicMock()
    job = service.start(db_session, host, None, queue=queue)
    assert job["method"] == "debian-full-upgrade" and job["to_version"] == "13"
    assert job["status"] == "pending" and job["from_version"] == "12"
    sent = queue.enqueue_message.call_args.kwargs
    assert sent["message_data"]["data"]["command_type"] == "os_release_upgrade"
    assert sent["message_data"]["data"]["parameters"]["job_id"] == job["id"]
    # The result is found again through the envelope's id.
    assert sent["message_id"] == sent["message_data"]["message_id"]


def test_start_refuses_an_ineligible_host(db_session):
    host = _db_host(db_session, _report({"method": None, "supported": False,
                                         "reason": "rolling_release"}))  # fmt: skip
    with pytest.raises(service.ReleaseUpgradeError) as refused:
        service.start(db_session, host, None, queue=MagicMock())
    assert refused.value.code == "rolling_release"


def _job(db_session, host, **values):
    job = models.ReleaseUpgradeJob(host_id=host.id, method="leapp", **values)
    db_session.add(job)
    db_session.flush()
    return job


def test_record_result_failure_and_launch(db_session):
    host = _db_host(db_session, None)
    failed = _job(db_session, host, status="pending")
    assert service.record_result(
        db_session,
        host.id,
        {"success": False, "error": "leapp is not installed",
         "result": {"job_id": str(failed.id), "method": "leapp"}},
    )  # fmt: skip
    assert failed.status == "failed" and "leapp" in failed.error_message
    launched = _job(db_session, host, status="pending")
    assert service.record_result(
        db_session, host.id, {"success": True, "result": {"job_id": str(launched.id)}}
    )
    assert launched.status == "running" and launched.started_at is not None
    # A terminal job is never reopened.
    assert not service.record_result(
        db_session, host.id, {"success": True, "result": {"job_id": str(failed.id)}}
    )


def test_record_result_output_tail_and_fallback_job(db_session):
    host = _db_host(db_session, None)
    job = _job(db_session, host, status="pending")
    service.record_result(
        db_session,
        host.id,
        {"success": False, "result": {"result": {"stderr": "E: broken"}}},
    )
    assert job.status == "failed" and job.error_message == "E: broken"


def test_reconcile_from_version_and_last_result(db_session):
    host = _db_host(db_session, None, release="Debian GNU/Linux 13")
    job = _job(db_session, host, status="running", from_version="12", to_version="13")
    assert service.reconcile(job, host) and job.status == "succeeded"
    other = _job(db_session, host, status="running", from_version="14.2-RELEASE")
    section = {"last_result": {"job_id": str(other.id), "status": "failed",
                               "detail": "boom"}}  # fmt: skip
    assert service.reconcile(other, host, section)
    assert other.status == "failed" and other.error_message == "boom"
    assert not service.reconcile(other, host, section)


def test_host_rows_carry_job_and_detected_targets(db_session):
    host = _db_host(db_session, _report({"method": "debian-full-upgrade",
                                         "supported": True, "current": "12"}))  # fmt: skip
    db_session.add(
        models.PackageUpdate(
            host_id=host.id,
            package_name="Fedora Release Upgrade",
            current_version="12",
            available_version="Debian 13",
            package_manager="fedora-release",
            update_type="enhancement",
            discovered_at=NOW,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    _job(db_session, host, status="failed", error_message="x")
    db_session.flush()
    with patch.object(db_session, "commit"):
        rows = service.host_rows(db_session, [host])
    assert rows[0]["targets"] == ["13"] and rows[0]["job"]["status"] == "failed"
    assert service.reports_method(host)
