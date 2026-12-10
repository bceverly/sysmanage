# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's end of the post-quantum agent channel (ROADMAP 28.23).

The protocol itself is in ``backend/security/pq_channel.py``; this module
fits it to the agent WebSocket:

- ``/api/agent/auth`` tells the agent the channel is offered
  (:func:`offered`), so a new agent never waits on an old server;
- the agent's first frame decides: a ``client_hello`` runs the handshake
  (:func:`open_channel`) and the connection's socket is replaced by a
  :class:`SecureSocket` that seals every message sent and opens every message
  received; any other first frame is an older agent speaking plain JSON, and
  is handed back to be processed as usual;
- when post-quantum authentication is REQUIRED (:func:`required`), a plain
  first frame closes the connection instead.

The server's long-term ML-DSA-87 key is the identity key of ROADMAP 28.18
(``server-identity-mldsa.key`` in the certificates directory), so the key an
agent pinned from the identity statement is the key that signs the channel.
"""

import asyncio
import functools
import os
import time
from typing import Optional, Tuple

from backend.security import identity_pq, pq_channel
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.websocket.pq_link")

# How long the agent has to send its client_finish.
HANDSHAKE_TIMEOUT_SECONDS = 30
# Close code for a refused or failed channel (4000-4999 are application codes).
CLOSE_CHANNEL_FAILED = 4430
CLOSE_CHANNEL_REQUIRED = 4431


@functools.lru_cache(maxsize=1)
def _signing_key():
    """The ML-DSA-87 identity key, loaded once per process (None if unusable)."""
    try:
        return identity_pq.load_or_create_key()
    except (OSError, ValueError) as error:
        logger.error("Post-quantum channel unavailable: identity key: %s", error)
        return None


def signing_key():
    """The ML-DSA-87 identity key (None if unusable): it signs the channel and
    the sealed-poll key (backend/api/agent_poll_sealed.py)."""
    return _signing_key()


def offered() -> bool:
    """Whether this server can run the channel (library AND key)."""
    return pq_channel.supported() and _signing_key() is not None


def key_sha256() -> Optional[str]:
    """What agents pin: SHA-256 of the raw ML-DSA public key, lowercase hex."""
    key = _signing_key()
    if key is None:
        return None
    return pq_channel.key_sha256(key.public_key().public_bytes_raw())


def required_flag_path() -> str:
    """``<data dir>/tls/pq-channel-required``: present = refuse plain agents."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import post_quantum

    return os.path.join(
        os.path.dirname(post_quantum.flag_path()), "pq-channel-required"
    )


def required() -> bool:
    """Whether agents without the post-quantum channel are refused."""
    return os.path.exists(required_flag_path())


class SecureSocket:
    """A Starlette WebSocket whose text messages travel sealed.

    Only ``send_text`` and ``receive_text`` change; everything else (close,
    client, headers ...) is the underlying socket's.  Sends are serialized:
    the receiver's counter expects frames in the order they were sealed.
    """

    def __init__(self, websocket, session: pq_channel.Session):
        self._websocket = websocket
        self._session = session
        self._send_lock = asyncio.Lock()
        self.pq_channel = True

    def __getattr__(self, name):
        return getattr(self._websocket, name)

    async def send_text(self, data: str) -> None:
        async with self._send_lock:
            await self._websocket.send_text(self._session.seal(data))

    async def receive_text(self) -> str:
        return self._session.open(await self._websocket.receive_text())


async def _handshake(websocket, client_hello: str) -> SecureSocket:
    key = _signing_key()
    if key is None or not pq_channel.supported():
        raise pq_channel.ChannelError(
            "this server cannot run the post-quantum channel (no ML-KEM / "
            "ML-DSA in its crypto library, or no identity key)"
        )
    server = pq_channel.ServerHandshake(key)
    await websocket.send_text(server.reply(client_hello))
    finish = await asyncio.wait_for(
        websocket.receive_text(), timeout=HANDSHAKE_TIMEOUT_SECONDS
    )
    server_finish, session = server.accept(finish)
    await websocket.send_text(server_finish)
    return SecureSocket(websocket, session)


async def open_channel(connection) -> Tuple[Optional[str], Optional[float]]:
    """Read the agent's first frame and set the connection up accordingly.

    Returns ``(first_message, received_at)`` for an agent speaking plain JSON
    (the caller processes it as usual), or ``(None, None)`` once the channel
    is open.  Raises :class:`pq_channel.ChannelError` when the connection must
    be closed; the caller closes it with :data:`CLOSE_CHANNEL_FAILED`.
    """
    connection.channel_ready.clear()
    try:
        return await _open(connection)
    finally:
        connection.channel_ready.set()


async def _open(connection) -> Tuple[Optional[str], Optional[float]]:
    websocket = connection.websocket
    first = await websocket.receive_text()
    received_at = time.time()
    if not pq_channel.is_client_hello(first):
        connection.pq_channel = False
        if required():
            raise pq_channel.ChannelError(
                "post-quantum authentication is required and this agent did "
                "not open the post-quantum channel (upgrade the agent)"
            )
        return first, received_at
    try:
        connection.websocket = await _handshake(websocket, first)
    except asyncio.TimeoutError as error:
        raise pq_channel.ChannelError(
            "the agent did not finish the handshake"
        ) from error
    connection.pq_channel = True
    logger.info(
        "Post-quantum channel open (%s) for connection %s",
        pq_channel.SUITE,
        connection.agent_id,
    )
    return None, None
