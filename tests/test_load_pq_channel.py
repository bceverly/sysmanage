# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""The load harness's agents speak the real post-quantum channel
(``--pq-channel``): checked against the server's own handshake code."""

import asyncio
import json

import pytest

from backend.security import pq_channel

pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
from cryptography.hazmat.primitives.asymmetric import (  # noqa: E402  pylint: disable=wrong-import-position
    mldsa,
)

from tests.load import fleet  # noqa: E402  pylint: disable=wrong-import-position


class _Pipe:
    """One end of an in-memory websocket."""

    def __init__(self, inbox, outbox):
        self.inbox, self.outbox = inbox, outbox

    async def send(self, text):
        await self.outbox.put(text)

    async def recv(self):
        return await self.inbox.get()

    def __aiter__(self):
        return self

    async def __anext__(self):
        frame = await self.inbox.get()
        if frame is None:
            raise StopAsyncIteration
        return frame


def test_the_simulated_agent_opens_the_real_channel():
    async def scenario():
        to_server, to_agent = asyncio.Queue(), asyncio.Queue()
        agent_end, server_end = _Pipe(to_agent, to_server), _Pipe(to_server, to_agent)
        server = pq_channel.ServerHandshake(mldsa.MLDSA87PrivateKey.generate())

        async def serve():
            await server_end.send(server.reply(await server_end.recv()))
            finish, session = server.accept(await server_end.recv())
            await server_end.send(finish)
            return session

        sealed, session = await asyncio.gather(fleet._open_channel(agent_end), serve())
        # Agent -> server: sealed on the wire, readable by the server.
        await sealed.send('{"message_type": "heartbeat"}')
        frame = await to_server.get()
        assert "heartbeat" not in frame
        opened = json.loads(session.open(frame))
        assert opened["message_type"] == "heartbeat"
        # Server -> agent: the agent's frames come out opened.
        await to_agent.put(session.seal('{"command": "x"}'))
        await to_agent.put(None)
        received = [text async for text in sealed]
        assert received == ['{"command": "x"}']

    asyncio.run(scenario())
