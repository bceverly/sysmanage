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
  first frame closes the connection instead;
- an agent that knows this server takes the connection token inside the
  channel (``pq_channel_token`` in the /api/agent/auth answer) connects with
  no ``?token=`` in the URL and sends the token as its first sealed message
  (:data:`TOKEN_MESSAGE`), so it never crosses classical TLS.  The server
  checks it (:func:`token_check`, bound to the client address as the URL
  token is) before reading anything else.

The server's long-term ML-DSA-87 key is the identity key of ROADMAP 28.18
(``server-identity-mldsa.key`` in the certificates directory), so the key an
agent pinned from the identity statement is the key that signs the channel.
"""

import asyncio
import functools
import json
import os
import time
from typing import Optional, Tuple

from backend.security import identity_pq, pq_channel
from backend.security.communication_security import websocket_security
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.websocket.pq_link")

# How long the agent has to send its client_finish.
HANDSHAKE_TIMEOUT_SECONDS = 30
# Close code for a refused or failed channel (4000-4999 are application codes).
CLOSE_CHANNEL_FAILED = 4430
CLOSE_CHANNEL_REQUIRED = 4431
# A refused connection token closes as a refused ``?token=`` does, so the
# agent fetches a fresh one.
CLOSE_TOKEN_REFUSED = 4001
# The first sealed message of an agent that kept its token out of the URL.
TOKEN_MESSAGE = "channel_token"
# The /api/agent/auth field saying this server takes the token in the channel.
TOKEN_IN_CHANNEL_VERSION = 1


class TokenRefused(pq_channel.ChannelError):
    """The connection token sent inside the channel is missing or invalid."""

    close_code = CLOSE_TOKEN_REFUSED


def close_code(error: Exception) -> int:
    """The WebSocket close code for a channel failure."""
    return getattr(error, "close_code", CLOSE_CHANNEL_FAILED)


def token_check(client_host: str, connection=None):
    """A checker for the token an agent sends inside the channel: the same
    validation, bound to the same address, as a ``?token=`` gets.  An accepted
    token also records the host it was issued to on ``connection``
    (security/session_binding.py)."""

    def check(token: str):
        checked = websocket_security.validate_connection_token(token, client_host)
        if checked[0] and connection is not None:
            connection.token_host_id = websocket_security.token_host_id(token)
        return checked

    return check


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


async def open_channel(
    connection, check_token=None
) -> Tuple[Optional[str], Optional[float]]:
    """Read the agent's first frame and set the connection up accordingly.

    Returns ``(first_message, received_at)`` for an agent speaking plain JSON
    (the caller processes it as usual), or ``(None, None)`` once the channel
    is open.  ``check_token`` (:func:`token_check`) is given when the agent
    connected without ``?token=``: it must then open the channel and send its
    token first.  Raises :class:`pq_channel.ChannelError` when the connection
    must be closed; the caller closes it with :func:`close_code`.
    """
    connection.channel_ready.clear()
    try:
        return await _open(connection, check_token)
    finally:
        connection.channel_ready.set()


async def _receive_token(connection, check_token) -> None:
    """The agent's first sealed message: its connection token, checked."""
    try:
        frame = await asyncio.wait_for(
            connection.websocket.receive_text(), timeout=HANDSHAKE_TIMEOUT_SECONDS
        )
        message = json.loads(frame)
    except (asyncio.TimeoutError, ValueError) as error:
        raise TokenRefused("the agent sent no connection token") from error
    if not isinstance(message, dict) or message.get("message_type") != TOKEN_MESSAGE:
        raise TokenRefused(
            "the agent's first message on the channel was not its connection token"
        )
    checked = check_token(str(message.get("token") or ""))  # (valid, id, error)
    if not checked[0]:
        raise TokenRefused(f"connection token refused: {checked[2]}")


async def _open(connection, check_token) -> Tuple[Optional[str], Optional[float]]:
    websocket = connection.websocket
    if check_token is None:
        first = await websocket.receive_text()
    else:
        # No token in the URL: nothing has authenticated this socket yet, so
        # it may not sit silent holding a connection (found 2026-12-10: an
        # anonymous socket that never spoke was kept open for good).
        try:
            first = await asyncio.wait_for(
                websocket.receive_text(), timeout=HANDSHAKE_TIMEOUT_SECONDS
            )
        except asyncio.TimeoutError as error:
            raise pq_channel.ChannelError(
                "no connection token and no handshake from the agent"
            ) from error
    received_at = time.time()
    if not pq_channel.is_client_hello(first):
        connection.pq_channel = False
        if check_token is not None:
            raise pq_channel.ChannelError(
                "no connection token: an agent that leaves it out of the URL "
                "must open the post-quantum channel"
            )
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
    if check_token is not None:
        await _receive_token(connection, check_token)
    logger.info(
        "Post-quantum channel open (%s) for connection %s",
        pq_channel.SUITE,
        connection.agent_id,
    )
    return None, None
