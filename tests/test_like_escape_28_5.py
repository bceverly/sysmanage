# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.5 web application review (d): ``%`` and ``_`` typed into a
search box, or reported by an agent, are characters, never LIKE wildcards.

Each test stores one row whose text holds the literal character and one
that a wildcard would also match, then shows only the literal row comes
back.  On the old code every ``%`` search matched every row and ``_``
matched any single character.
"""

import uuid
from datetime import datetime, timezone

from backend.api import audit_log as al
from backend.api import config_mgmt_prereq as prereq
from backend.api import host_utils
from backend.api import packages_helpers as ph
from backend.persistence import models
from backend.persistence.models.federation import FederationHostDirectory
from backend.services import asset_discovery_review as review
from backend.services import asset_discovery_service as discovery
from backend.services import backup_clone
from backend.services import backup_drill_net
from backend.services import federation_host_directory_service as fhd


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(db, fqdn="h1.lan"):
    host = models.Host(id=uuid.uuid4(), fqdn=fqdn, approval_status="approved")
    db.add(host)
    db.commit()
    return host


# --- audit log search --------------------------------------------------------


def _audit(db, description, entity_name):
    db.add(
        models.AuditLog(
            id=uuid.uuid4(),
            action_type="UPDATE",
            entity_type="host",
            entity_name=entity_name,
            description=description,
            result="SUCCESS",
            timestamp=_now(),
        )
    )


def _audit_search(db, term):
    filters = al.AuditLogFilters(
        user_id=None,
        action_type=None,
        entity_type=None,
        result=None,
        category=None,
        entry_type=None,
        search=term,
        start_date=None,
        end_date=None,
    )
    query = al._apply_audit_filters(db.query(models.AuditLog), filters)
    return sorted(row.description for row in query)


def test_audit_search_percent_is_a_character(db_session):
    _audit(db_session, "rate 100% reached", "web1")
    _audit(db_session, "rebooted", "web2")
    db_session.commit()
    assert _audit_search(db_session, "%") == ["rate 100% reached"]


def test_audit_search_underscore_is_a_character(db_session):
    _audit(db_session, "set max_conn", "db1")
    _audit(db_session, "set maxXconn", "db2")
    db_session.commit()
    assert _audit_search(db_session, "max_conn") == ["set max_conn"]
    # A plain term still matches case-insensitively as before.
    assert _audit_search(db_session, "MAX") == ["set maxXconn", "set max_conn"]


# --- installed packages of a host -------------------------------------------


def _installed(db, host_id, name, description=""):
    db.add(
        models.SoftwarePackage(
            host_id=host_id,
            package_name=name,
            package_description=description,
            package_version="1.0",
            package_manager="apt",
            created_at=_now(),
            updated_at=_now(),
        )
    )


def test_host_package_search_takes_wildcards_literally(db_session):
    host = _host(db_session)
    _installed(db_session, host.id, "lib_foo")
    _installed(db_session, host.id, "libXfoo")
    _installed(db_session, host.id, "curl", "100% safe")
    db_session.commit()

    def names(term):
        found = host_utils.get_host_software_packages(str(host.id), search=term)
        return sorted(p["package_name"] for p in found["items"])

    assert names("lib_foo") == ["lib_foo"]
    assert names("%") == ["curl"]


def test_prereq_prefilter_takes_the_tail_literally(db_session):
    host = _host(db_session)
    _installed(db_session, host.id, "py3-ansible_core")
    _installed(db_session, host.id, "py3-ansibleXcore")
    db_session.commit()
    rows = prereq._candidate_packages(db_session, host, "py3*-ansible_core")
    assert [r["package_name"] for r in rows] == ["py3-ansible_core"]


# --- the package catalog ----------------------------------------------------


def _available(db, name):
    db.add(
        models.AvailablePackage(
            package_name=name,
            package_version="1.0",
            package_manager="apt",
            os_name="Ubuntu",
            os_version="26.04",
            last_updated=_now(),
            created_at=_now(),
        )
    )


def test_catalog_search_and_count_take_wildcards_literally(db_session):
    _available(db_session, "g_cc")
    _available(db_session, "gXcc")
    _available(db_session, "vim")
    db_session.commit()
    found = ph.search_packages_sync("g_c", None, None, None, 20, 0)
    assert [p["name"] for p in found] == ["g_cc"]
    assert ph.search_packages_count_sync("%", None, None, None)["total_count"] == 0
    assert ph.search_packages_count_sync("g_", None, None, None)["total_count"] == 1


# --- federation host directory ----------------------------------------------


def _directory(db, fqdn, ipv4):
    db.add(
        FederationHostDirectory(
            host_id=uuid.uuid4(), site_id=uuid.uuid4(), fqdn=fqdn, ipv4=ipv4
        )
    )


def test_federation_host_search_takes_wildcards_literally(db_session):
    _directory(db_session, "app_1.lan", "10.0.0.1")
    _directory(db_session, "appX1.lan", "10.0.0.2")
    db_session.commit()
    rows, total = fhd.search_hosts(db_session, free_text="app_1")
    assert (total, [r.fqdn for r in rows]) == (1, ["app_1.lan"])
    rows, total = fhd.search_hosts(db_session, fqdn_contains="%")
    assert total == 0
    rows, total = fhd.search_hosts(db_session, ipv4_contains="10.0.0._")
    assert total == 0


# --- discovered devices -----------------------------------------------------


def test_discovered_device_search_takes_wildcards_literally(db_session):
    for identity in ("aa:bb_cc", "aa:bbXcc"):
        db_session.add(
            models.DiscoveredAsset(
                identity=identity,
                identity_kind="mac",
                first_seen_at=_now(),
                last_seen_at=_now(),
            )
        )
    db_session.commit()
    page = review.list_devices(db_session, status="unmanaged", search="bb_cc")
    assert [d["identity"] for d in page["devices"]] == ["aa:bb_cc"]
    assert review.list_devices(db_session, status="unmanaged", search="%")["total"] == (
        0
    )


# --- names reported by agents or typed for clones ---------------------------


def test_clone_name_check_takes_wildcards_literally(db_session):
    _host(db_session, "webXserver.lan")
    # On the old code "web_server" matched "webXserver.lan" and was refused.
    assert backup_clone._name_free(db_session, None, "web_server") is True
    assert backup_clone._name_free(db_session, None, "webXserver") is False


def test_tenant_mirror_compares_the_reported_release_literally(db_session):
    db_session.add(
        models.HostDefaultMirror(
            platform="linux", version_key="26.04", os_family="ubuntu"
        )
    )
    db_session.commit()
    source = models.Host(platform_release="% 26.04")
    # A "%" release from an agent no longer matches every mirror.
    assert backup_drill_net._tenant_mirror(db_session, source) == []


def test_tap_mac_suffix_is_matched_literally(db_session):
    host = _host(db_session)
    db_session.add(
        models.NetworkInterface(
            host_id=host.id,
            interface_name="eth0",
            mac_address="52:54:00:12:34:56",
            last_updated=_now(),
        )
    )
    db_session.commit()
    keys = {"macs": [], "mac_suffixes": ["%"], "ips": []}
    assert discovery._fleet_rows(db_session, keys) == []
    keys["mac_suffixes"] = [":12:34:56"]
    assert len(discovery._fleet_rows(db_session, keys)) == 1
