# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""httpx clients that never read more than a set number of bytes (28.5).

The server fetches from URLs an administrator types in (Grafana, Graylog,
Prometheus).  A plain ``client.get`` reads the whole body into memory,
however large, so a wrong or hostile URL could make the server hold
gigabytes.  These clients stream every response and stop at ``max_bytes``
(counted after decompression, so a small gzip bomb is caught too): a body
over the cap raises :class:`ResponseTooLarge`, a :class:`httpx.RequestError`,
so the callers' existing ``except httpx.HTTPError`` paths handle it and the
message says what happened.

A response the caller asked to stream (``client.stream(...)``) is left to
the caller.
"""

from typing import Any, List

import httpx

from backend.i18n import _

# A health or API answer is a few KiB; 4 MiB is generous.
DEFAULT_MAX_BYTES = 4 * 1024 * 1024


class ResponseTooLarge(httpx.RequestError):
    """The response body is larger than the client's cap."""

    def __init__(self, request: httpx.Request, max_bytes: int):
        super().__init__(
            _(
                "The response from {host} is larger than {limit} bytes; not read."
            ).format(host=request.url.host, limit=max_bytes),
            request=request,
        )
        self.max_bytes = max_bytes


def _declared_too_large(response: httpx.Response, max_bytes: int) -> bool:
    try:
        return int(response.headers.get("content-length", "0")) > max_bytes
    except ValueError:
        return False


def _keep(response: httpx.Response, chunks: List[bytes]) -> None:
    # What httpx's own Response.read() does once the stream is consumed, so
    # .content, .text and .json() work as after a plain request.
    response._content = b"".join(chunks)  # pylint: disable=protected-access


def _add(chunks: List[bytes], chunk: bytes, total: int, max_bytes: int) -> int:
    total += len(chunk)
    if total > max_bytes:
        raise OverflowError
    chunks.append(chunk)
    return total


def read_capped(response: httpx.Response, max_bytes: int) -> bytes:
    """Read a streamed ``response`` into memory, at most ``max_bytes``."""
    if _declared_too_large(response, max_bytes):
        response.close()
        raise ResponseTooLarge(response.request, max_bytes)
    chunks: List[bytes] = []
    total = 0
    try:
        for chunk in response.iter_bytes():
            total = _add(chunks, chunk, total, max_bytes)
    except OverflowError as exc:
        raise ResponseTooLarge(response.request, max_bytes) from exc
    finally:
        response.close()
    _keep(response, chunks)
    return response.content


async def aread_capped(response: httpx.Response, max_bytes: int) -> bytes:
    """Async :func:`read_capped`."""
    if _declared_too_large(response, max_bytes):
        await response.aclose()
        raise ResponseTooLarge(response.request, max_bytes)
    chunks: List[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total = _add(chunks, chunk, total, max_bytes)
    except OverflowError as exc:
        raise ResponseTooLarge(response.request, max_bytes) from exc
    finally:
        await response.aclose()
    _keep(response, chunks)
    return response.content


class BoundedClient(httpx.Client):
    """An ``httpx.Client`` whose plain requests read at most ``max_bytes``."""

    def __init__(self, *args: Any, max_bytes: int = DEFAULT_MAX_BYTES, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.max_bytes = max_bytes

    def send(self, request: httpx.Request, *, stream: bool = False, **kwargs: Any):
        response = super().send(request, stream=True, **kwargs)
        if not stream:
            read_capped(response, self.max_bytes)
        return response


class BoundedAsyncClient(httpx.AsyncClient):
    """An ``httpx.AsyncClient`` whose plain requests read at most ``max_bytes``."""

    def __init__(self, *args: Any, max_bytes: int = DEFAULT_MAX_BYTES, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.max_bytes = max_bytes

    async def send(
        self, request: httpx.Request, *, stream: bool = False, **kwargs: Any
    ):
        response = await super().send(request, stream=True, **kwargs)
        if not stream:
            await aread_capped(response, self.max_bytes)
        return response
