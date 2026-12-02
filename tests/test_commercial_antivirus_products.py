# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Several commercial antivirus products per host (2026-12-02).

The agent's report (a current agent's ``products`` list, an older agent's
one product in the message's own fields), the rows it leaves, the host's
two relationships and the two API routes.
"""

import uuid
from unittest.mock import Mock, patch

import pytest
from fastapi import HTTPException

from backend.api import commercial_antivirus_status as api
from backend.api.handlers import commercial_antivirus_handlers as handlers
from backend.api.handlers.software_package_handlers import (
    handle_commercial_antivirus_status_update as reexported,
)
from backend.persistence import models

HOST_ID = "550e8400-e29b-41d4-a716-446655440077"

FALCON = {
    "product_name": "CrowdStrike Falcon",
    "product_version": "7.18.17106.0",
    "vendor": "crowdstrike",
    "service_enabled": True,
    "antivirus_enabled": True,
    "on_demand_scan": False,
    "mode": "normal",
}
DEFENDER = {
    "product_name": "Microsoft Defender",
    "product_version": "4.18.24090.11",
    "vendor": "defender",
    "service_enabled": True,
    "antivirus_enabled": True,
    "realtime_protection_enabled": False,
    "full_scan_age": 4294967295,
    "signature_last_updated": "2026-12-01T08:15:00",
    "on_demand_scan": True,
    "mode": "passive",
}


@pytest.fixture
def connection():
    conn = Mock()
    conn.host_id = HOST_ID
    conn.hostname = "av-host"
    return conn


@pytest.fixture
def host(session):
    row = models.Host(
        id=HOST_ID,
        fqdn="av-host.example.com",
        ipv4="192.0.2.7",
        active=True,
        platform="Windows",
        approval_status="approved",
    )
    session.add(row)
    session.commit()
    return row


def _rows(session):
    return (
        session.query(models.CommercialAntivirusStatus)
        .filter(models.CommercialAntivirusStatus.host_id == HOST_ID)
        .order_by(models.CommercialAntivirusStatus.position)
        .all()
    )


async def _send(session, connection, message):
    with patch("backend.utils.host_validation.validate_host_id", return_value=True):
        return await handlers.handle_commercial_antivirus_status_update(
            session, connection, message
        )


class TestCleaning:
    def test_unknown_vendor_and_mode_and_wrong_types_are_dropped(self):
        row = handlers.clean_product(
            {
                "product_name": "  Sophos Protection for Linux  ",
                "vendor": "acme",
                "mode": "turbo",
                "service_enabled": "yes",
                "full_scan_age": True,
                "quick_scan_age": -3,
                "signature_last_updated": "not a time",
                "product_version": {"x": 1},
            }
        )
        assert row["product_name"] == "Sophos Protection for Linux"
        assert row["vendor"] is None and row["mode"] is None
        assert row["service_enabled"] is None
        assert row["full_scan_age"] is None and row["quick_scan_age"] is None
        assert row["signature_last_updated"] is None
        assert row["product_version"] is None

    def test_no_product_name_is_no_product(self):
        assert handlers.clean_product({"vendor": "sophos"}) is None
        assert handlers.clean_product("Sophos") is None

    def test_an_older_agent_sends_one_product_in_the_message_itself(self):
        rows = handlers.products_of({"hostname": "x", **DEFENDER})
        assert [r["product_name"] for r in rows] == ["Microsoft Defender"]

    def test_the_list_wins_over_the_repeated_first_product(self):
        rows = handlers.products_of({**FALCON, "products": [FALCON, DEFENDER]})
        assert [r["vendor"] for r in rows] == ["crowdstrike", "defender"]

    def test_duplicates_are_dropped_and_the_list_is_bounded(self):
        many = [dict(FALCON, product_name=f"P{i}") for i in range(20)]
        rows = handlers.products_of({"products": [FALCON, FALCON] + many})
        assert len(rows) == handlers.MAX_PRODUCTS
        assert rows[0]["product_name"] == "CrowdStrike Falcon"
        assert rows[1]["product_name"] == "P0"


class TestHandler:
    @pytest.mark.asyncio
    async def test_every_product_is_stored_in_order(self, session, connection, host):
        result = await _send(
            session, connection, {**FALCON, "products": [FALCON, DEFENDER]}
        )
        assert result["message_type"] == "commercial_antivirus_status_update_ack"
        rows = _rows(session)
        assert [(r.position, r.vendor) for r in rows] == [
            (0, "crowdstrike"),
            (1, "defender"),
        ]
        assert rows[0].on_demand_scan is False
        assert rows[1].mode == "passive"
        assert rows[1].full_scan_age == 4294967295
        assert rows[1].signature_last_updated.isoformat() == "2026-12-01T08:15:00"

    @pytest.mark.asyncio
    async def test_a_new_report_replaces_the_old_one(self, session, connection, host):
        await _send(session, connection, {"products": [FALCON, DEFENDER]})
        await _send(session, connection, {"products": [DEFENDER]})
        assert [r.vendor for r in _rows(session)] == ["defender"]
        assert _rows(session)[0].position == 0

    @pytest.mark.asyncio
    async def test_an_empty_list_clears_the_host(self, session, connection, host):
        await _send(session, connection, {"products": [FALCON]})
        await _send(session, connection, {"product_name": None, "products": []})
        assert not _rows(session)

    @pytest.mark.asyncio
    async def test_an_older_agent_still_works(self, session, connection, host):
        legacy = {k: v for k, v in DEFENDER.items() if k not in ("vendor", "mode")}
        await _send(session, connection, legacy)
        rows = _rows(session)
        assert len(rows) == 1 and rows[0].vendor is None and rows[0].position == 0

    @pytest.mark.asyncio
    async def test_unregistered_connection_is_refused(self, session):
        conn = Mock(spec=[])
        result = await handlers.handle_commercial_antivirus_status_update(
            session, conn, {"products": [FALCON]}
        )
        assert result["error_type"] == "host_not_registered"

    @pytest.mark.asyncio
    async def test_a_database_failure_is_an_error_answer(
        self, session, connection, host
    ):
        with patch.object(session, "commit", side_effect=RuntimeError("boom")):
            result = await _send(session, connection, {"products": [FALCON]})
        assert result["error_type"] == "operation_failed"

    def test_the_old_import_path_still_works(self):
        assert reexported is handlers.handle_commercial_antivirus_status_update


class TestRelationshipsAndApi:
    @pytest.mark.asyncio
    async def test_the_first_product_is_the_hosts_status(
        self, session, connection, host
    ):
        await _send(session, connection, {"products": [FALCON, DEFENDER]})
        session.expire_all()
        fresh = session.get(models.Host, uuid.UUID(HOST_ID))
        assert fresh.commercial_antivirus_status.vendor == "crowdstrike"
        assert [p.vendor for p in fresh.commercial_antivirus_products] == [
            "crowdstrike",
            "defender",
        ]
        assert api.get_commercial_antivirus_status(HOST_ID, db=session).vendor == (
            "crowdstrike"
        )
        listed = api.get_commercial_antivirus_products(HOST_ID, db=session)
        assert [p.position for p in listed] == [0, 1]

    def test_the_list_route_checks_the_host(self, session):
        with pytest.raises(HTTPException) as bad:
            api.get_commercial_antivirus_products("nope", db=session)
        assert bad.value.status_code == 400
        with pytest.raises(HTTPException) as missing:
            api.get_commercial_antivirus_products(str(uuid.uuid4()), db=session)
        assert missing.value.status_code == 404

    def test_the_response_model_carries_the_new_fields(self):
        fields = api.CommercialAntivirusStatusResponse.model_fields
        for name in ("vendor", "position", "on_demand_scan", "mode"):
            assert name in fields
