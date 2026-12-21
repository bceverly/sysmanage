# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Defender signature updates are not pending updates; signature age shows
on the host's antivirus details instead (2026-12-20).

* a Defender definition update a (pre-change) agent still reports is
  dropped, so the stored row disappears on the host's next report, and
  every other Windows update stays;
* the engine version and a UTC signature time are stored;
* each product's answer carries its signature age and ``signature_stale``
  past three days -- the Malware page's ClamAV rule and constant.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest

from backend.api import commercial_antivirus_status as api
from backend.api.handlers import commercial_antivirus_handlers as handlers
from backend.api.handlers.software_package_handlers import (
    handle_package_updates_update,
)
from backend.persistence import models
from backend.services import malware_signature_db
from backend.services import windows_definition_updates as wdu

HOST_ID = "550e8400-e29b-41d4-a716-446655440088"
NOW = datetime(2026, 12, 20, 21, 0, 0)

# As x13s's agent (3.16.1.21) reported it.
DEFENDER_SIGNATURES = {
    "package_name": "Security Intelligence Update for Microsoft Defender "
    "Antivirus - KB2267602 (Version 1.467.95.0) - Current Channel (Broad)",
    "current_version": "installed",
    "available_version": "Rev.200",
    "package_manager": "Windows Update",
    "update_type": "regular",
    "categories": [
        {"Name": "Definition Updates"},
        {"Name": "Microsoft Defender Antivirus"},
    ],
    "update_id": "b5f5b3a4-0000-0000-0000-000000000001",
}
CUMULATIVE = {
    "package_name": "2026-12 Cumulative Update for Windows 11 (KB5070000)",
    "current_version": "installed",
    "available_version": "Rev.1",
    "package_manager": "Windows Update",
    "update_type": "security",
    "is_security_update": True,
    "categories": [{"Name": "Security Updates"}],
    "update_id": "c0000000-0000-0000-0000-000000000002",
}


@pytest.fixture
def connection():
    conn = Mock()
    conn.host_id = HOST_ID
    conn.hostname = "x13s-like"
    conn.is_mock_connection = False
    return conn


@pytest.fixture
def host(session):
    row = models.Host(
        id=HOST_ID,
        fqdn="win.example.com",
        ipv4="192.0.2.8",
        active=True,
        platform="Windows",
        approval_status="approved",
    )
    session.add(row)
    session.commit()
    return row


def _names(session):
    return sorted(
        row.package_name
        for row in session.query(models.PackageUpdate).filter_by(host_id=HOST_ID)
    )


class TestDefinitionUpdateRule:
    def test_the_reported_defender_update_is_a_definition_update(self):
        assert wdu.is_definition_update(DEFENDER_SIGNATURES)

    def test_by_category_id_name_kb_or_title(self):
        base = {"package_manager": "Windows Update", "package_name": "x"}
        assert wdu.is_definition_update(
            dict(base, categories=[{"Id": wdu.CATEGORY_ID.upper()}])
        )
        assert wdu.is_definition_update(
            dict(base, categories={"Name": "Definition Updates"})
        )
        for name in (
            "Definition Update for Microsoft Security Essentials - KB2461484",
            "Windows Defender - KB915597",
            "Security Intelligence Update for Microsoft Defender Antivirus",
        ):
            assert wdu.is_definition_update(dict(base, package_name=name)), name

    def test_everything_else_is_kept(self):
        assert not wdu.is_definition_update(CUMULATIVE)
        assert not wdu.is_definition_update(
            dict(DEFENDER_SIGNATURES, package_manager="winget")
        )
        assert not wdu.is_definition_update(
            {"package_manager": "Windows Update", "categories": ["Definition Updates"],
             "package_name": "Update for Microsoft Defender Antivirus antimalware "
             "platform - KB4052623"}
        )  # fmt: skip
        assert not wdu.is_definition_update("KB2267602")
        assert wdu.without_definition_updates([DEFENDER_SIGNATURES, CUMULATIVE]) == [
            CUMULATIVE
        ]


class TestStoredUpdates:
    @pytest.mark.asyncio
    async def test_a_lingering_definition_row_goes_on_the_next_report(
        self, session, connection, host
    ):
        with patch("backend.utils.host_validation.validate_host_id", return_value=True):
            await handle_package_updates_update(
                session, connection, {"available_updates": [CUMULATIVE]}
            )
            session.add(
                models.PackageUpdate(
                    host_id=HOST_ID,
                    package_name=DEFENDER_SIGNATURES["package_name"],
                    current_version="installed",
                    available_version="Rev.200",
                    package_manager="Windows Update",
                    update_type="enhancement",
                    discovered_at=NOW,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            session.commit()
            assert len(_names(session)) == 2
            result = await handle_package_updates_update(
                session,
                connection,
                {"available_updates": [DEFENDER_SIGNATURES, CUMULATIVE]},
            )
        assert result["message_type"] == "success"
        assert _names(session) == [CUMULATIVE["package_name"]]


class TestEngineVersionAndTimes:
    def test_engine_version_and_utc_signature_time_are_cleaned(self):
        row = handlers.clean_product(
            {
                "product_name": "Microsoft Defender",
                "engine_version": " 1.1.26110.12 ",
                "signature_last_updated": "2026-12-20T13:19:36+00:00",
                "quick_scan_end_time": "2026-12-20T08:13:20+05:00",
            }
        )
        assert row["engine_version"] == "1.1.26110.12"
        assert row["signature_last_updated"] == datetime(2026, 12, 20, 13, 19, 36)
        assert row["quick_scan_end_time"] == datetime(2026, 12, 20, 3, 13, 20)

    def test_a_long_engine_version_is_cut(self):
        row = handlers.clean_product({"product_name": "P", "engine_version": "9" * 300})
        assert len(row["engine_version"]) == 100


class TestSignatureAge:
    def test_the_rule_is_the_malware_pages_three_days(self):
        assert api.SIGNATURE_MAX_AGE_DAYS == malware_signature_db.MAX_AGE_DAYS == 3

    def test_age_in_days(self):
        assert api.signature_age_days(None) is None
        assert api.signature_age_days(NOW - timedelta(hours=36), NOW) == 1.5
        assert api.signature_age_days(NOW + timedelta(hours=2), NOW) == 0.0

    def test_stale_only_past_three_days(self):
        assert not api.signature_stale(None, NOW)
        assert not api.signature_stale(NOW - timedelta(days=3), NOW)
        assert api.signature_stale(NOW - timedelta(days=3, seconds=1), NOW)

    def test_an_aware_time_is_compared_as_utc(self):
        aware = (NOW - timedelta(days=4)).replace(tzinfo=timezone.utc)
        assert api.signature_stale(aware, NOW)

    @pytest.mark.asyncio
    async def test_both_routes_answer_with_age_and_staleness(
        self, session, connection, host
    ):
        fresh = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=12)
        old = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=5)
        products = [
            {"product_name": "Microsoft Defender", "vendor": "defender",
             "engine_version": "1.1.26110.12", "signature_version": "1.467.95.0",
             "signature_last_updated": fresh.isoformat()},
            {"product_name": "Symantec Endpoint Protection", "vendor": "symantec",
             "signature_last_updated": old.isoformat()},
            {"product_name": "SentinelOne", "vendor": "sentinelone"},
        ]  # fmt: skip
        with patch("backend.utils.host_validation.validate_host_id", return_value=True):
            await handlers.handle_commercial_antivirus_status_update(
                session, connection, {"products": products}
            )
        listed = api.get_commercial_antivirus_products(HOST_ID, db=session)
        assert [(p.signature_stale, p.signature_max_age_days) for p in listed] == [
            (False, 3),
            (True, 3),
            (False, 3),
        ]
        assert listed[0].engine_version == "1.1.26110.12"
        assert listed[0].signature_age_days == 0.5
        assert listed[1].signature_age_days == 5.0
        assert listed[2].signature_age_days is None
        first = api.get_commercial_antivirus_status(HOST_ID, db=session)
        assert first.signature_age_days == 0.5 and first.signature_stale is False
