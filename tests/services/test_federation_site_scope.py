# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Federation trust boundaries in the OSS service layer (ROADMAP 28.4).

* A compromised site cannot write or read another site's rows at the
  coordinator: command results, host-directory rows and secret-lease
  correlation keys are scoped to the authenticated site, and every batch
  and field is bounded.
* A site obeys only its own coordinator: an enrolled site never re-pins a
  coordinator certificate or identity key, a suspended one never takes a
  different identity key, and a policy never moves to an older version.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from backend.persistence.db import Base
from backend.persistence.models.federation import (
    FED_LEASE_ACTIVE,
    FederationHostDirectory,
)
from backend.services import federation_coordinator_service as csvc
from backend.services import federation_dispatch_service as dsvc
from backend.services import federation_inbox_service as isvc
from backend.services import federation_rollup_service as rsvc
from backend.services import federation_secret_lease_service as lsvc
from backend.services import federation_site_ingest as ingest
from backend.services import federation_site_service as ssvc
from tests.federation_crypto import make_identity_keypair, quick_enroll


@pytest.fixture
def session():
    engine = sa.create_engine("sqlite:///:memory:")
    try:
        Base.metadata.create_all(
            engine,
            tables=[
                t
                for name, t in Base.metadata.tables.items()
                if name.startswith("federation_")
            ],
        )
        maker = sessionmaker(bind=engine, expire_on_commit=False)
        with maker() as sess:
            yield sess
    finally:
        engine.dispose()


@pytest.fixture
def two_sites(session):
    site_a = quick_enroll(session, name="site-a", url="https://a.example")
    site_b = quick_enroll(session, name="site-b", url="https://b.example")
    session.commit()
    return site_a, site_b


# ----- command results ------------------------------------------------------


def test_site_cannot_complete_another_sites_command(session, two_sites):
    site_a, site_b = two_sites
    cmd_b = dsvc.dispatch_command(
        session, command_type="reboot", target_site_id=site_b.id
    )
    session.commit()

    updated, skipped = ingest.apply_site_command_results(
        session,
        site_a.id,
        [{"command_id": str(cmd_b.id), "status": "failed", "result_summary": "x"}],
    )
    session.commit()

    assert updated == 0
    # Same answer as an unknown id: site A learns nothing about site B.
    assert skipped == [{"command_id": str(cmd_b.id), "reason": "not_found"}]
    row = dsvc.get_command(session, cmd_b.id)
    assert row.status == dsvc.STATUS_QUEUED_AT_SITE
    assert row.result_summary is None


def test_site_completes_its_own_command(session, two_sites):
    site_a = two_sites[0]
    cmd = dsvc.dispatch_command(
        session, command_type="reboot", target_site_id=site_a.id
    )
    session.commit()
    updated, skipped = ingest.apply_site_command_results(
        session,
        str(site_a.id),
        [{"command_id": str(cmd.id), "status": "failed", "result_summary": {"e": 1}}],
    )
    session.commit()
    assert (updated, skipped) == (1, [])
    row = dsvc.get_command(session, cmd.id)
    assert row.status == "failed"
    assert row.result_summary == '{"e": 1}'


def test_command_result_summary_is_bounded(session, two_sites):
    site_a = two_sites[0]
    cmd = dsvc.dispatch_command(
        session, command_type="reboot", target_site_id=site_a.id
    )
    session.commit()
    huge = "x" * (ingest.MAX_RESULT_SUMMARY_LENGTH + 500)
    ingest.apply_site_command_results(
        session,
        site_a.id,
        [{"command_id": str(cmd.id), "status": "failed", "result_summary": huge}],
    )
    assert len(dsvc.get_command(session, cmd.id).result_summary) == (
        ingest.MAX_RESULT_SUMMARY_LENGTH
    )


def test_too_many_command_results_refused(session, two_sites):
    site_a = two_sites[0]
    rows = [{"command_id": str(uuid.uuid4()), "status": "failed"}] * (
        ingest.MAX_COMMAND_RESULTS + 1
    )
    with pytest.raises(ingest.BatchTooLargeError):
        ingest.apply_site_command_results(session, site_a.id, rows)


def test_command_results_must_be_a_list(session, two_sites):
    site_a = two_sites[0]
    with pytest.raises(ValueError):
        ingest.apply_site_command_results(session, site_a.id, {"a": 1})


# ----- host directory ---------------------------------------------------------


def test_directory_batch_skips_another_sites_host(session, two_sites):
    site_a, site_b = two_sites
    owned = uuid.uuid4()
    ingest.ingest_host_directory_batch(
        session, site_b.id, [{"host_id": str(owned), "fqdn": "b1.example"}]
    )
    session.commit()

    count = ingest.ingest_host_directory_batch(
        session,
        site_a.id,
        [
            {"host_id": str(owned), "fqdn": "stolen.example", "status": "down"},
            {"host_id": str(uuid.uuid4()), "fqdn": "a1.example"},
        ],
    )
    session.commit()

    assert count == 1
    row = session.get(FederationHostDirectory, owned)
    assert row.site_id == site_b.id
    assert row.fqdn == "b1.example"
    assert row.status is None


def test_directory_batch_bounds(session, two_sites, monkeypatch):
    site_a = two_sites[0]
    monkeypatch.setattr(ingest, "MAX_HOST_DIRECTORY_ENTRIES", 2)
    with pytest.raises(ingest.BatchTooLargeError):
        ingest.ingest_host_directory_batch(
            session, site_a.id, [{"host_id": str(uuid.uuid4()), "fqdn": "x"}] * 3
        )


@pytest.mark.parametrize(
    "field,value",
    [
        ("fqdn", "h" * 256),
        ("ipv4", "1" * 46),
        ("status", ["not", "text"]),
        ("geo_latitude", 91.5),
        ("geo_longitude", "east"),
        ("tags_json", {"a": 1}),
    ],
)
def test_directory_row_values_must_fit(session, two_sites, field, value):
    site_a = two_sites[0]
    row = {"host_id": str(uuid.uuid4()), "fqdn": "ok.example", field: value}
    assert ingest.ingest_host_directory_batch(session, site_a.id, [row]) == 0


# ----- rollups and metadata ------------------------------------------------------


def test_breakdown_and_cve_lists_are_bounded(session, two_sites):
    site_a = two_sites[0]
    too_many = {f"os{i}": 1 for i in range(rsvc.MAX_BREAKDOWN_KEYS + 1)}
    with pytest.raises(ValueError):
        rsvc.record_host_rollup_snapshot(
            session,
            site_id=site_a.id,
            host_count=1,
            active_count=1,
            os_breakdown=too_many,
        )
    with pytest.raises(ValueError):
        rsvc.record_vulnerability_rollup_snapshot(
            session,
            site_id=site_a.id,
            top_cve_ids=["CVE-1"] * (rsvc.MAX_TOP_CVE_IDS + 1),
        )
    with pytest.raises(ValueError):
        rsvc.record_compliance_rollup_snapshot(
            session,
            site_id=site_a.id,
            baseline="b" * 65,
            score_percent=None,
            hosts_in_scope=0,
            hosts_compliant=0,
            hosts_noncompliant=0,
        )


def test_site_capabilities_are_bounded(session, two_sites):
    site_a = two_sites[0]
    huge = ["m" * 100] * 1000
    with pytest.raises(ValueError):
        ssvc.apply_site_metadata(session, site_a.id, {"capabilities": huge})


# ----- secret lease requests ------------------------------------------------------


def _request(session, site, key="corr-1", **overrides):
    fields = {
        "host_id": "host-1",
        "secret_name": "db",
        "backend_role": "readonly",
        "kind": "token",
        "correlation_key": key,
    }
    fields.update(overrides)
    return lsvc.record_requested_lease(session, site_id=site.id, **fields)


def test_correlation_key_is_scoped_to_the_site(session, two_sites):
    site_a, site_b = two_sites
    squatted = _request(session, site_a, key="shared-key")
    session.commit()
    mine = _request(session, site_b, key="shared-key")
    session.commit()
    assert mine.id != squatted.id
    assert mine.site_id == site_b.id
    # The same site re-sending its key still gets its own row back.
    assert _request(session, site_b, key="shared-key").id == mine.id


def test_open_lease_count_is_capped(session, two_sites, monkeypatch):
    site_a, site_b = two_sites
    monkeypatch.setattr(lsvc, "MAX_OPEN_LEASES_PER_SITE", 2)
    _request(session, site_a, key="k1")
    lease = _request(session, site_a, key="k2")
    lease.status = FED_LEASE_ACTIVE
    session.commit()
    with pytest.raises(lsvc.TooManyOpenLeasesError):
        _request(session, site_a, key="k3")
    # Another site's quota is its own.
    assert _request(session, site_b, key="k3").site_id == site_b.id


@pytest.mark.parametrize(
    "overrides",
    [
        {"host_id": "h" * 256},
        {"kind": "k" * 41},
        {"correlation_key": "c" * 65},
        {"backend_role": 7},
        {"ttl_seconds": "3600"},
    ],
)
def test_lease_request_fields_are_bounded(session, two_sites, overrides):
    site_a = two_sites[0]
    with pytest.raises(ValueError):
        _request(session, site_a, **overrides)


# ----- the site keeps its coordinator ------------------------------------------------


def _enroll_site_side(session, key_pem):
    csvc.start_enrollment(
        session,
        coordinator_url="https://coord.example",
        coordinator_tls_cert_pem="cert-1",
        coordinator_identity_public_key_pem=key_pem,
    )
    csvc.mark_enrolled(session, site_id=uuid.uuid4(), site_tls_cert_pem="site")
    session.commit()


def test_enrolled_site_refuses_a_new_coordinator_identity(session):
    _priv, pinned = make_identity_keypair()
    _priv2, rogue = make_identity_keypair()
    _enroll_site_side(session, pinned)
    with pytest.raises(csvc.InvalidCoordinatorStateError):
        csvc.start_enrollment(
            session,
            coordinator_url="https://coord.example",
            coordinator_tls_cert_pem="rogue-cert",
            coordinator_identity_public_key_pem=rogue,
        )
    session.rollback()
    row = csvc.get_coordinator(session)
    assert row.coordinator_identity_public_key_pem == pinned
    assert row.coordinator_tls_cert_pem == "cert-1"


def test_suspended_site_refuses_a_different_identity_key(session):
    _priv, pinned = make_identity_keypair()
    _priv2, rogue = make_identity_keypair()
    _enroll_site_side(session, pinned)
    csvc.mark_suspended(session)
    session.commit()
    with pytest.raises(csvc.InvalidCoordinatorStateError):
        csvc.start_enrollment(
            session,
            coordinator_url="https://coord.example",
            coordinator_tls_cert_pem="cert-2",
            coordinator_identity_public_key_pem=rogue,
        )
    # The same identity (a rotated TLS cert) is still accepted.
    csvc.start_enrollment(
        session,
        coordinator_url="https://coord.example",
        coordinator_tls_cert_pem="cert-2",
        coordinator_identity_public_key_pem=pinned,
    )
    assert csvc.get_coordinator(session).coordinator_tls_cert_pem == "cert-2"


# ----- policy versions only move forward -----------------------------------------------


def test_older_policy_version_never_replaces_a_newer_one(session):
    pid = uuid.uuid4()
    isvc.receive_policy(
        session,
        policy_id=pid,
        policy_type="t",
        name="n",
        definition={"v": 3},
        version=3,
    )
    session.commit()
    isvc.receive_policy(
        session,
        policy_id=pid,
        policy_type="t",
        name="n",
        definition={"v": 1},
        version=1,
    )
    session.commit()
    row = isvc.get_received_policy(session, pid)
    assert row.version == 3
    assert row.definition_json == '{"v": 3}'


@pytest.mark.parametrize("version", ["5", 2.5, True, 0])
def test_policy_version_must_be_a_positive_integer(session, version):
    with pytest.raises(ValueError):
        isvc.receive_policy(
            session,
            policy_id=uuid.uuid4(),
            policy_type="t",
            name="n",
            definition={},
            version=version,
        )


def test_replayed_command_after_completion_is_not_requeued(session):
    cid = uuid.uuid4()
    isvc.receive_command(session, command_id=cid, command_type="reboot")
    isvc.update_command_status(session, cid, new_status=isvc.CMD_STATUS_IN_PROGRESS)
    isvc.update_command_status(session, cid, new_status=isvc.CMD_STATUS_COMPLETED)
    session.commit()
    again = isvc.receive_command(session, command_id=cid, command_type="reboot")
    assert again.status == isvc.CMD_STATUS_COMPLETED
