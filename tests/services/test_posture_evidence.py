# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Installation evidence for the punch list (21.4 S3), against a real schema.

The properties: an unreadable domain is LEFT OUT (the engine reports it
missing), never defaulted; backups outside multi-tenancy are UNAVAILABLE;
unknown hosts are counted as unknown, never ok -- no report, a stale report
and a scan without a verdict all count as unknown.
"""

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.persistence.models.server_configuration import (
    SINGLETON_SERVER_CONFIG_ID,
)
from backend.services import posture_evidence as pe

NOW = datetime(2026, 9, 27, 12, 0, 0)


@pytest.fixture
def factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    with patch.object(pe.dbm, "get_engine", return_value=engine), patch.object(
        pe.config, "get_max_failed_logins", return_value=5
    ), patch.object(pe.config, "get_jwt_auth_timeout", return_value=6000), patch.object(
        pe.config, "is_vault_enabled", return_value=True
    ), patch.object(
        pe.config, "get_multitenancy_config", return_value={"enabled": False}
    ), patch.object(
        pe.settings_service, "get_setting", return_value=None
    ):
        yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _host(db, name, **kw):
    host = models.Host(
        id=uuid.uuid4(), fqdn=name, active=True, approval_status="approved", **kw
    )
    db.add(host)
    db.flush()
    return host


def _settings(evidence):
    return {(s["domain"], s["key"]): s["value"] for s in evidence["settings"]}


def _coverage(evidence):
    return {c["coverage"]: c for c in evidence["coverage"]}


def test_server_and_tenant_settings_are_read(factory):
    with factory() as db:
        db.add(models.User(userid="a@b.c", is_admin=True, active=True))
        db.commit()
        with patch(
            "backend.services.server_config_service.get_server_role",
            return_value="standard",
        ), patch(
            "backend.services.server_config_service.get_federation_role",
            return_value="none",
        ):
            evidence = pe.gather(db, None, NOW)
    s = _settings(evidence)
    assert s[("identity", "admins_total")] == "1"
    assert s[("identity", "admins_mfa_enrolled")] == "0"
    assert s[("identity", "mfa_admin_required")] == "0"
    # Phishing-resistant MFA (passkeys): scope off, nobody has one yet.
    assert s[("identity", "mfa_phishing_resistant_scope")] == "off"
    assert s[("identity", "admins_passkey_enrolled")] == "0"
    assert s[("identity", "users_total")] == "1"
    assert s[("identity", "users_passkey_enrolled")] == "0"
    assert s[("session", "session_timeout_seconds")] == "6000"
    assert s[("secrets", "openbao_enabled")] == "1"
    assert s[("platform_role", "air_gap_role")] == "standard"
    assert s[("alerting", "channels")] == "0"
    assert evidence["domains"]["backup"] == {"available": False}
    assert ("backup", "enabled") not in s


def test_passkey_evidence_counts_usable_passkeys(factory):
    with factory() as db:
        admin = models.User(userid="a@b.c", is_admin=True, active=True)
        other = models.User(userid="d@b.c", is_admin=False, active=True)
        db.add_all([admin, other])
        db.flush()
        for user, disabled in ((admin, None), (other, NOW)):
            db.add(
                models.UserPasskey(
                    user_id=user.id,
                    name="k",
                    credential_id=str(user.id),
                    public_key="pk",
                    transports=[],
                    created_at=NOW,
                    disabled_at=disabled,
                )
            )
        db.add(
            models.MfaSettings(
                id=models.SINGLETON_MFA_SETTINGS_ID, phishing_resistant_scope="admins"
            )
        )
        db.commit()
        values = pe._passkey_evidence(  # pylint: disable=protected-access
            db, db.query(models.MfaSettings).first(), [admin.id]
        )
    assert values == {
        "mfa_phishing_resistant_scope": "admins",
        "admins_passkey_enrolled": 1,
        "users_total": 2,
        "users_passkey_enrolled": 1,
    }


def test_an_unreadable_domain_is_left_out_not_defaulted(factory):
    with factory() as db, patch.object(
        pe, "_audit_retention", side_effect=RuntimeError("boom")
    ):
        evidence = pe.gather(db, None, NOW)
    assert "audit_retention" not in evidence["domains"]
    assert not [s for s in evidence["settings"] if s["domain"] == "audit_retention"]


def test_a_failed_backup_read_is_missing_not_unavailable(factory):
    with factory() as db, patch.object(
        pe, "_backup", side_effect=RuntimeError("registry down")
    ):
        evidence = pe.gather(db, "t1", NOW)
    assert "backup" not in evidence["domains"]


def test_coverage_counts_unknown_hosts_as_unknown(factory):
    with factory() as db:
        ok = _host(db, "ok", fips_status="enabled")
        off = _host(db, "off", fips_status="available")
        _host(db, "na", fips_status="not_applicable")
        silent = _host(db, "silent", fips_status=None)
        db.add(
            models.AntivirusStatus(
                host_id=ok.id, software_name="clamav", enabled=True, last_updated=NOW
            )
        )
        db.add(
            models.AntivirusStatus(
                host_id=off.id, software_name="clamav", enabled=False, last_updated=NOW
            )
        )
        db.add(
            models.FirewallStatus(
                host_id=ok.id,
                firewall_name="ufw",
                enabled=True,
                last_updated=NOW - timedelta(hours=1),
            )
        )
        db.add(
            models.FirewallStatus(
                host_id=off.id,
                firewall_name="ufw",
                enabled=True,
                last_updated=NOW - timedelta(days=5),
            )
        )  # stale
        db.add(
            models.HostVulnerabilityScan(
                host_id=ok.id,
                scanned_at=NOW,
                critical_count=0,
                risk_level="LOW",
                total_packages=1,
            )
        )
        db.add(
            models.HostVulnerabilityScan(
                host_id=off.id,
                scanned_at=NOW,
                critical_count=2,
                risk_level="CRITICAL",
                total_packages=1,
            )
        )
        db.add(
            models.HostVulnerabilityScan(
                host_id=silent.id,
                scanned_at=NOW,
                critical_count=0,
                risk_level="UNKNOWN",
                total_packages=0,
            )
        )
        db.commit()
        cov = _coverage(pe.gather(db, None, NOW))
    assert cov["fips"] == {
        "coverage": "fips",
        "hosts_total": 3,
        "hosts_ok": 1,
        "hosts_failing": 1,
        "hosts_unknown": 1,
    }
    assert (
        cov["antivirus"]["hosts_ok"],
        cov["antivirus"]["hosts_failing"],
        cov["antivirus"]["hosts_unknown"],
    ) == (1, 1, 2)
    assert (cov["firewall"]["hosts_ok"], cov["firewall"]["hosts_unknown"]) == (1, 3)
    # No verdict is not a clean verdict.
    assert (
        cov["critical_vulnerabilities"]["hosts_ok"],
        cov["critical_vulnerabilities"]["hosts_failing"],
        cov["critical_vulnerabilities"]["hosts_unknown"],
    ) == (1, 1, 2)
    # No compliance scan is FAILING coverage: "is every host scanned" is the question.
    assert cov["compliance_scan"]["hosts_failing"] == 4


def test_unapproved_hosts_are_not_counted(factory):
    with factory() as db:
        _host(db, "pending", fips_status="enabled").approval_status = "pending"
        db.commit()
        assert _coverage(pe.gather(db, None, NOW))["fips"]["hosts_total"] == 0


def test_backups_with_no_command_are_not_enabled(factory):
    """Found live: per-tenant backups default to ON, so with no backup command
    on the server a 24 h RPO was "enabled" and could never be met."""
    from unittest.mock import MagicMock  # noqa: PLC0415

    backup = MagicMock()
    backup.tenant_rpo_seconds.return_value = 86400
    backup.get_backup_config.return_value.backup_command = None
    with factory() as _db, patch.object(
        pe.config, "get_multitenancy_config", return_value={"enabled": True}
    ), patch.dict("sys.modules", {"backend.services.tenant_backup": backup}), patch(
        "backend.services.tenant_backup", backup, create=True
    ):
        values = pe._backup("t1", NOW)  # pylint: disable=protected-access
    assert values["enabled"] == "0"
    assert values["last_success_age_seconds"] == 10**12  # never backed up


# -- 21.6 S5: network discovery on the punch list ---------------------------


def test_without_the_discovery_engine_the_domain_is_unavailable(factory):
    from backend.services import asset_discovery_shim  # noqa: PLC0415

    with factory() as db, patch.object(
        asset_discovery_shim, "engine_available", return_value=False
    ):
        evidence = pe.gather(db, None, NOW)
    assert evidence["domains"]["network_discovery"] == {"available": False}
    assert not [k for k in _settings(evidence) if k[0] == "network_discovery"]


def test_discovery_counts_match_the_review_page(factory):
    from backend.services import asset_discovery_shim  # noqa: PLC0415
    from backend.services import network_discovery_policy  # noqa: PLC0415

    with factory() as db, patch.object(
        asset_discovery_shim, "engine_available", return_value=True
    ):
        agent = _host(db, "agent")
        for mac, ip in (
            ("00:1a:2b:00:00:01", "10.0.0.21"),
            ("00:1a:2b:00:00:02", "10.0.0.22"),
        ):
            asset = models.DiscoveredAsset(
                identity=mac, identity_kind="mac", mac=mac, mac_locally_administered=False, last_ip=ip,
            )  # fmt: skip
            db.add(asset)
            db.flush()
            db.add(
                models.DiscoveredAssetSighting(
                    asset_id=asset.id,
                    observer_host_id=agent.id,
                    network="10.0.0.0/24",
                    sightings=1,
                )
            )
        network_discovery_policy.set_policy(db, True, 300, "op@x")
        db.flush()
        evidence = pe.gather(db, None, NOW)
    settings = _settings(evidence)
    assert evidence["domains"]["network_discovery"] == {"available": True}
    assert settings[("network_discovery", "enabled")] == "1"
    assert settings[("network_discovery", "unmanaged")] == "2"
    assert settings[("network_discovery", "networks_with_unmanaged")] == "1"


# -- 21.3 S5: malware on the punch list --------------------------------------


def test_without_the_malware_engine_the_domain_is_unavailable(factory):
    from backend.services import malware_shim  # noqa: PLC0415

    with factory() as db, patch.object(
        malware_shim, "engine_available", return_value=False
    ):
        evidence = pe.gather(db, None, NOW)
    assert evidence["domains"]["malware"] == {"available": False}
    assert not [k for k in _settings(evidence) if k[0] == "malware"]


def test_malware_counts_and_stale_scans(factory):
    import json  # noqa: PLC0415
    from datetime import timedelta  # noqa: PLC0415

    from backend.services import malware_shim  # noqa: PLC0415

    with factory() as db, patch.object(
        malware_shim, "engine_available", return_value=True
    ):
        fresh, old, never = (_host(db, n) for n in ("fresh", "old", "never"))
        for host in (fresh, old, never):
            host.agent_capabilities = json.dumps({"commands": ["run_malware_scan"]})
        for host, age in ((fresh, 1), (old, 40)):
            db.add(
                models.MalwareScanRun(
                    host_id=host.id, requested_by="op", paths=["/tmp"], status="completed",
                    legs={"feed": {"status": "ran"},
                          "signatures": {"status": "not_run", "reason": "insufficient_memory"}},
                    finished_at=NOW - timedelta(days=age),
                )  # fmt: skip
            )
        db.add(
            models.MalwareFinding(
                host_id=fresh.id, path="/var/www/x", path_hash="h", signature="S",
                leg="feed", severity="critical", status="open",
            )  # fmt: skip
        )
        db.flush()
        evidence = pe.gather(db, None, NOW)
    settings = _settings(evidence)
    assert evidence["domains"]["malware"] == {"available": True}
    assert settings[("malware", "equipped")] == "3"
    # never scanned + scanned 40 days ago: a clean scan from last month proves nothing.
    assert settings[("malware", "hosts_unscanned")] == "2"
    assert settings[("malware", "open_high")] == "1"
    assert settings[("malware", "legs_skipped")] == "2"


# -- 28.5: OpenBAO unseal material escrow on the punch list ------------------


@pytest.mark.parametrize("state", ["ok", "unconfirmed", "changed"])
def test_the_unseal_escrow_state_is_supplied(factory, state):
    with factory() as db, patch.object(
        pe.openbao_escrow, "status", return_value={"state": state}
    ):
        evidence = pe.gather(db, None, NOW)
    assert evidence["domains"]["openbao_unseal"] == {"available": True}
    assert _settings(evidence)[("openbao_unseal", "escrow_state")] == state


@pytest.mark.parametrize("state", ["not_applicable", "unknown"])
def test_unseal_escrow_that_cannot_be_known_is_unavailable(factory, state):
    with factory() as db, patch.object(
        pe.openbao_escrow, "status", return_value={"state": state}
    ):
        evidence = pe.gather(db, None, NOW)
    assert evidence["domains"]["openbao_unseal"] == {"available": False}
    assert not [k for k in _settings(evidence) if k[0] == "openbao_unseal"]


def test_a_failed_unseal_escrow_read_is_missing_not_unavailable(factory):
    with factory() as db, patch.object(
        pe.openbao_escrow, "status", side_effect=OSError("state dir")
    ):
        evidence = pe.gather(db, None, NOW)
    assert "openbao_unseal" not in evidence["domains"]


def test_unseal_escrow_reads_the_server_database(factory, tmp_path):
    """The confirmed fingerprint lives in the bootstrap database's
    server_configuration, which the gatherer reads through ``main``."""
    with patch(
        "backend.services.server_restart.request_path",
        return_value=str(tmp_path / "restart-request"),
    ), patch(
        "backend.services.server_restart.helper_installed", return_value=False
    ), patch(
        "backend.services.openbao_health.configured", return_value=True
    ):
        (tmp_path / "openbao-unseal.sha256").write_text("a" * 64 + "\n")
        with factory() as db:
            evidence = pe.gather(db, None, NOW)
        assert _settings(evidence)[("openbao_unseal", "escrow_state")] == "unconfirmed"
        with factory() as db:
            db.add(
                models.ServerConfiguration(
                    id=SINGLETON_SERVER_CONFIG_ID,
                    openbao_unseal_fingerprint="a" * 64,
                )
            )
            db.commit()
            evidence = pe.gather(db, None, NOW)
        assert _settings(evidence)[("openbao_unseal", "escrow_state")] == "ok"


def test_the_unseal_remedy_is_guided_to_the_openbao_settings():
    from backend.services import posture_remedies  # noqa: PLC0415

    assert posture_remedies.GUIDED["save_openbao_unseal_material"] == "openbao_settings"


def test_the_phishing_resistant_remedy_goes_to_the_authentication_settings():
    """28.33: the Pro+ check PM-MFA-PHISHING-RESISTANT names this remedy; the
    UI links its target to Settings > Authentication."""
    from backend.services import posture_remedies  # noqa: PLC0415

    assert (
        posture_remedies.GUIDED["require_phishing_resistant_mfa"]
        == "authentication_settings"
    )
