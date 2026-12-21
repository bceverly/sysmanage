# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.5 web application review (d): bodies fetched from URLs an
administrator sets are read at most up to a cap, while streaming, and a
larger body is refused with a clear error instead of filling memory."""

import gzip
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from backend.api import grafana_integration as grafana
from backend.api import graylog_integration as graylog
from backend.utils import bounded_http as bh


def _streamed(body: bytes, headers=None):
    """A transport that sends ``body`` in 1 KiB chunks with no length."""

    def handler(request):
        def chunks():
            for i in range(0, len(body), 1024):
                yield body[i : i + 1024]

        return httpx.Response(200, headers=headers or {}, content=chunks())

    return httpx.MockTransport(handler)


def test_a_small_body_reads_as_before():
    with bh.BoundedClient(transport=_streamed(b'{"ok": 1}'), max_bytes=64) as c:
        response = c.get("http://grafana.lan/api/health")
    assert response.json() == {"ok": 1}
    assert response.text == '{"ok": 1}'


def test_a_large_streamed_body_is_refused_while_reading():
    seen = []

    def handler(request):
        def chunks():
            for _ in range(1000):
                seen.append(1)
                yield b"x" * 1024

        return httpx.Response(200, content=chunks())

    with bh.BoundedClient(transport=httpx.MockTransport(handler), max_bytes=4096) as c:
        with pytest.raises(bh.ResponseTooLarge) as caught:
            c.get("http://grafana.lan/api/health")
    # Stopped just past the cap, not after reading the whole megabyte.
    assert len(seen) <= 6
    assert "grafana.lan" in str(caught.value) and "4096" in str(caught.value)
    assert isinstance(caught.value, httpx.HTTPError)


def test_a_declared_length_over_the_cap_is_refused_before_reading():
    def handler(request):
        return httpx.Response(200, headers={"content-length": "999999"}, content=b"")

    with bh.BoundedClient(transport=httpx.MockTransport(handler), max_bytes=10) as c:
        with pytest.raises(bh.ResponseTooLarge):
            c.get("http://x.lan/")


def test_the_cap_counts_decompressed_bytes():
    bomb = gzip.compress(b"\0" * 200_000)
    transport = _streamed(bomb, {"content-encoding": "gzip"})
    with bh.BoundedClient(transport=transport, max_bytes=50_000) as c:
        with pytest.raises(bh.ResponseTooLarge):
            c.get("http://x.lan/")


def test_a_caller_stream_is_left_to_the_caller():
    with bh.BoundedClient(transport=_streamed(b"y" * 5000), max_bytes=10) as c:
        with c.stream("GET", "http://x.lan/") as response:
            assert len(response.read()) == 5000


async def test_the_async_client_caps_too():
    async def handler(request):
        return httpx.Response(200, content=b"z" * 5000)

    transport = httpx.MockTransport(handler)
    async with bh.BoundedAsyncClient(transport=transport, max_bytes=100) as c:
        with pytest.raises(bh.ResponseTooLarge):
            await c.get("http://prom.lan/-/healthy")
    async with bh.BoundedAsyncClient(transport=transport, max_bytes=9000) as c:
        assert len((await c.get("http://prom.lan/-/healthy")).content) == 5000


@pytest.mark.parametrize(
    "module,probe,status",
    [
        (grafana, "_probe_grafana", grafana.GrafanaHealthStatus),
        (graylog, "_probe_graylog", graylog.GraylogHealthStatus),
    ],
)
def test_an_oversized_integration_answer_is_a_clear_error(module, probe, status):
    request = httpx.Request("GET", "http://big.lan/api/health")
    with patch.object(
        module, probe, side_effect=bh.ResponseTooLarge(request, bh.DEFAULT_MAX_BYTES)
    ):
        if module is grafana:
            result = grafana._probe_grafana_safely(None, None, "http://big.lan")
        else:
            result = graylog._probe_graylog_safely(
                None, SimpleNamespace(), "http://big.lan"
            )
    assert isinstance(result, status)
    assert result.healthy is False
    assert "big.lan" in result.error and "larger than" in result.error


def test_the_integrations_use_the_bounded_client():
    assert grafana.BoundedClient is bh.BoundedClient
    assert graylog.BoundedClient is bh.BoundedClient
