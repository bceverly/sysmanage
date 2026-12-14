# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The host's public IP is the address the server sees (2026-12-14).

No agent asks a third party for its own address any more; the WebSocket
handshake and each HTTP poll record the real client address.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.services import host_public_address as hpa
from backend.services.geolocation_service import GeoResult

LOOKUP = "backend.services.geolocation_service.lookup_ip"
PUBLIC = "8.8.4.4"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(public_ip=None, country=None, resolved_at=None, opted_out=False):
    tags = MagicMock()
    tags.filter_by.return_value.first.return_value = object() if opted_out else None
    return SimpleNamespace(
        fqdn="h.example",
        tags=tags,
        public_ip=public_ip,
        public_ip_resolved_at=resolved_at,
        geo_country_code=country,
        geo_subdivision_code=None,
        geo_city=None,
        geo_latitude=None,
        geo_longitude=None,
    )


def _geo():
    return GeoResult("US", "US-CA", "Mountain View", 37.4, -122.1, "geolite2")


def test_seen_address_reads_only_a_real_string():
    assert hpa.seen_address(SimpleNamespace(peer_address=PUBLIC)) == PUBLIC
    assert hpa.seen_address(SimpleNamespace(peer_address="")) is None
    assert hpa.seen_address(SimpleNamespace()) is None
    assert hpa.seen_address(MagicMock()) is None  # a mock's attribute is no address


def test_a_poll_stores_and_resolves_a_new_address():
    host = _host()
    with patch(LOOKUP, return_value=_geo()) as lookup:
        hpa.note_polled_address(host, PUBLIC)
    lookup.assert_called_once_with(PUBLIC)
    assert host.public_ip == PUBLIC
    assert host.public_ip_resolved_at is not None
    assert host.geo_country_code == "US"
    assert host.geo_city == "Mountain View"


def test_a_resolved_address_is_not_looked_up_again():
    host = _host(public_ip=PUBLIC, country="US")
    with patch(LOOKUP) as lookup:
        hpa.note_polled_address(host, PUBLIC)
    lookup.assert_not_called()
    host.tags.filter_by.assert_not_called()  # cheap checks first


def test_an_unresolvable_address_is_retried_only_after_the_window():
    recent = _host(public_ip=PUBLIC, resolved_at=_now() - timedelta(minutes=5))
    old = _host(
        public_ip=PUBLIC,
        resolved_at=_now() - timedelta(seconds=hpa.RETRY_SECONDS + 60),
    )
    with patch(LOOKUP, return_value=None) as lookup:
        hpa.note_polled_address(recent, PUBLIC)
        hpa.note_polled_address(old, PUBLIC)
    lookup.assert_called_once_with(PUBLIC)


def test_a_private_address_clears_the_public_ip():
    host = _host(public_ip=PUBLIC, country="US", resolved_at=_now())
    with patch(LOOKUP) as lookup:
        hpa.note_polled_address(host, "10.1.2.3")
    lookup.assert_not_called()
    assert host.public_ip is None
    assert host.public_ip_resolved_at is None
    assert host.geo_country_code == "US"


def test_an_opted_out_host_keeps_no_address():
    host = _host(opted_out=True)
    with patch(LOOKUP) as lookup:
        hpa.note_polled_address(host, PUBLIC)
    lookup.assert_not_called()
    assert host.public_ip is None


def test_nothing_known_changes_nothing():
    host = _host(public_ip=PUBLIC)
    with patch(LOOKUP) as lookup:
        hpa.note_polled_address(None, PUBLIC)
        hpa.note_polled_address(host, "unknown")
        hpa.note_polled_address(host, None)
    lookup.assert_not_called()
    assert host.public_ip == PUBLIC


def test_a_failing_lookup_never_raises():
    host = _host()
    with patch(LOOKUP, side_effect=RuntimeError("boom")):
        hpa.note_polled_address(host, PUBLIC)
    assert host.public_ip == PUBLIC
    assert host.geo_country_code is None


@pytest.mark.asyncio
async def test_the_heartbeat_path_uses_the_connection_address():
    host = _host()
    with patch(LOOKUP, return_value=_geo()) as lookup:
        await hpa.note_seen_address(host, SimpleNamespace(peer_address=PUBLIC))
    lookup.assert_called_once_with(PUBLIC)
    assert host.public_ip == PUBLIC


@pytest.mark.asyncio
async def test_the_heartbeat_path_survives_a_broken_tag_query():
    host = _host()
    host.tags.filter_by.side_effect = RuntimeError("db gone")
    await hpa.note_seen_address(host, SimpleNamespace(peer_address=PUBLIC))
    assert host.public_ip is None
