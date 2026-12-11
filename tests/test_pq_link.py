# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's end of the post-quantum agent channel (ROADMAP 28.23)."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.security import pq_channel
from backend.services import tls_posture
from backend.websocket import pq_link, pq_upgrade_lane

if not pq_channel.supported():
    pytest.skip(
        "this cryptography's OpenSSL has no ML-KEM / ML-DSA", allow_module_level=True
    )

# pylint: disable-next=wrong-import-position,wrong-import-order
from cryptography.hazmat.primitives.asymmetric import mldsa  # noqa: E402

KEY = mldsa.MLDSA87PrivateKey.generate()
PIN = pq_channel.key_sha256(KEY.public_key().public_bytes_raw())


class FakeSocket:
    """A Starlette-shaped socket fed by a script of agent frames."""

    def __init__(self, frames):
        self.incoming = asyncio.Queue()
        for frame in frames:
            self.incoming.put_nowait(frame)
        self.sent = []
        self.client = SimpleNamespace(host="192.0.2.7")

    async def receive_text(self):
        return await self.incoming.get()

    async def send_text(self, text):
        self.sent.append(text)


class AgentSide(FakeSocket):
    """Plays a real agent: answers the server hello with a client finish."""

    def __init__(self, pinned=PIN):
        super().__init__([])
        self.client_handshake = pq_channel.ClientHandshake()
        self.incoming.put_nowait(self.client_handshake.hello())
        self.pinned = pinned
        self.session = None

    async def send_text(self, text):
        self.sent.append(text)
        if '"server_hello"' in text:
            self.incoming.put_nowait(self.client_handshake.finish(text, self.pinned))
        elif '"server_finish"' in text:
            self.session = self.client_handshake.complete(text)


@pytest.fixture(autouse=True)
def _identity(monkeypatch, tmp_path):
    monkeypatch.setattr(pq_link, "_signing_key", lambda: KEY)
    monkeypatch.setattr(
        pq_link, "required_flag_path", lambda: str(tmp_path / "pq-channel-required")
    )


def _connection(websocket):
    ready = asyncio.Event()
    ready.set()
    return SimpleNamespace(websocket=websocket, agent_id="conn-1", channel_ready=ready)


def test_offered_needs_the_library_and_the_key(monkeypatch):
    assert pq_link.offered()
    monkeypatch.setattr(pq_link, "_signing_key", lambda: None)
    assert not pq_link.offered()


def test_a_plain_first_frame_is_handed_back():
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    first, received_at = asyncio.run(pq_link.open_channel(connection))
    assert first == '{"message_type": "system_info"}'
    assert received_at is not None
    assert connection.pq_channel is False
    assert not isinstance(connection.websocket, pq_link.SecureSocket)


def test_a_plain_agent_enters_the_upgrade_lane_when_the_channel_is_required(tmp_path):
    """Not cut off: it can still be sent the agent update (pq_upgrade_lane)."""
    (tmp_path / "pq-channel-required").write_text("")
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    first, _at = asyncio.run(pq_link.open_channel(connection))
    assert first == '{"message_type": "system_info"}'
    assert connection.pq_channel is False
    assert pq_upgrade_lane.upgrade_only(connection)


def test_the_switch_moves_a_live_connection_in_and_out_of_the_lane(tmp_path):
    """Per message, not once at connect: an agent already connected without
    the channel joins the lane when it is required and leaves it when the
    requirement is turned off, without reconnecting (2026-12-11)."""
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    asyncio.run(pq_link.open_channel(connection))
    assert not pq_upgrade_lane.upgrade_only(connection)
    flag = tmp_path / "pq-channel-required"
    flag.write_text("")
    assert pq_upgrade_lane.upgrade_only(connection)
    flag.unlink()
    assert not pq_upgrade_lane.upgrade_only(connection)


def test_a_plain_agent_is_not_in_the_lane_while_the_channel_is_optional():
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    asyncio.run(pq_link.open_channel(connection))
    assert not pq_upgrade_lane.upgrade_only(connection)


def test_a_client_hello_opens_the_channel():
    agent = AgentSide()
    connection = _connection(agent)

    async def run():
        assert await pq_link.open_channel(connection) == (None, None)
        secured = connection.websocket
        await secured.send_text('{"command": "update"}')
        assert "update" not in agent.sent[-1]
        opened = agent.session.open(agent.sent[-1])
        assert opened == '{"command": "update"}'
        agent.incoming.put_nowait(agent.session.seal('{"message_type": "heartbeat"}'))
        return await secured.receive_text()

    assert asyncio.run(run()) == '{"message_type": "heartbeat"}'
    assert connection.pq_channel is True
    assert connection.websocket.client.host == "192.0.2.7"  # passed through


def test_an_injected_plain_frame_is_refused_after_the_handshake():
    agent = AgentSide()
    connection = _connection(agent)

    async def run():
        await pq_link.open_channel(connection)
        agent.incoming.put_nowait('{"message_type": "heartbeat"}')
        await connection.websocket.receive_text()

    with pytest.raises(pq_channel.ChannelError):
        asyncio.run(run())


def test_an_agent_that_never_finishes_times_out(monkeypatch):
    monkeypatch.setattr(pq_link, "HANDSHAKE_TIMEOUT_SECONDS", 0.05)
    hello = pq_channel.ClientHandshake().hello()
    connection = _connection(FakeSocket([hello]))
    with pytest.raises(pq_channel.ChannelError, match="did not finish"):
        asyncio.run(pq_link.open_channel(connection))


def test_a_server_without_a_key_refuses_the_hello(monkeypatch):
    monkeypatch.setattr(pq_link, "_signing_key", lambda: None)
    connection = _connection(AgentSide())
    with pytest.raises(pq_channel.ChannelError, match="cannot run"):
        asyncio.run(pq_link.open_channel(connection))


def test_concurrent_sends_stay_in_order():
    """Two tasks sending at once must not interleave seal and write: the
    agent's counter expects frames in sealed order."""
    agent = AgentSide()
    connection = _connection(agent)

    async def run():
        await pq_link.open_channel(connection)
        before = len(agent.sent)
        await asyncio.gather(
            *(connection.websocket.send_text(f'{{"n": {i}}}') for i in range(20))
        )
        return [agent.session.open(frame) for frame in agent.sent[before:]]

    opened = asyncio.run(run())
    assert sorted(opened) == sorted(f'{{"n": {i}}}' for i in range(20))


@pytest.mark.parametrize("value,expected", [(True, "authenticated"), (False, "none")])
def test_the_host_records_what_the_server_observed(value, expected):
    host = SimpleNamespace(pq_channel=None)
    tls_posture.note_channel(host, SimpleNamespace(pq_channel=value))
    assert host.pq_channel == expected


def test_a_queued_message_leaves_the_record_alone():
    host = SimpleNamespace(pq_channel="authenticated")
    tls_posture.note_channel(host, SimpleNamespace(is_mock_connection=True))
    assert host.pq_channel == "authenticated"


def test_a_send_during_the_handshake_waits_and_goes_out_sealed():
    """A queued command written mid-handshake would break it, and one dropped
    would be marked delivered: it waits, then travels inside the channel."""
    from backend.websocket.connection_manager import (  # noqa: PLC0415
        AgentConnection,
    )

    agent = AgentSide()
    connection = AgentConnection(agent)
    results = []

    async def scenario():
        async def queued_send():
            # Starts while the handshake is reading the client hello.
            await asyncio.sleep(0)
            results.append(await connection.send_message({"message_type": "x"}))

        task = asyncio.create_task(queued_send())
        await pq_link.open_channel(connection)
        await task

    asyncio.run(scenario())
    assert results == [True]
    assert not any('"message_type": "x"' in frame for frame in agent.sent)
    sealed = [frame for frame in agent.sent if '"smpq_data"' in frame]
    assert len(sealed) == 1
    opened = json.loads(agent.session.open(sealed[0]))
    assert opened["message_type"] == "x"
    assert connection.channel_ready.is_set()


def test_a_send_gives_up_when_the_handshake_never_finishes(monkeypatch):
    from backend.websocket import (  # noqa: PLC0415
        connection_manager,
    )

    monkeypatch.setattr(connection_manager, "CHANNEL_WAIT_SECONDS", 0.01)
    connection = connection_manager.AgentConnection(FakeSocket([]))
    connection.channel_ready.clear()
    assert asyncio.run(connection.send_message({"message_type": "x"})) is False
    assert connection.websocket.sent == []


# ------------------------------------------- the connection token in the channel


class TokenAgent(AgentSide):
    """An agent that left ``?token=`` out and sends it as its first sealed
    message (or ``first`` instead, to test what the server refuses)."""

    def __init__(self, first):
        super().__init__()
        self.first = first

    async def send_text(self, text):
        await super().send_text(text)
        if '"server_finish"' in text and self.first is not None:
            self.incoming.put_nowait(self.session.seal(self.first))


def _checker(seen):
    def check(token):
        seen.append(token)
        if token == "good-token":
            return True, "conn-7", "Token valid"
        return False, None, "Invalid token signature"

    return check


def _token_message(token):
    return json.dumps({"message_type": pq_link.TOKEN_MESSAGE, "token": token})


def test_a_token_inside_the_channel_is_checked_and_accepted():
    seen = []
    agent = TokenAgent(_token_message("good-token"))
    connection = _connection(agent)
    assert asyncio.run(pq_link.open_channel(connection, _checker(seen))) == (
        None,
        None,
    )
    assert seen == ["good-token"]
    assert connection.pq_channel is True
    # The token only ever crossed the wire sealed.
    assert not any("good-token" in frame for frame in agent.sent)


@pytest.mark.parametrize(
    "first,match",
    [
        (_token_message("forged"), "connection token refused"),
        ('{"message_type": "heartbeat"}', "not its connection token"),
        ("not json", "sent no connection token"),
    ],
)
def test_a_bad_or_missing_token_inside_the_channel_is_refused(first, match):
    connection = _connection(TokenAgent(first))
    with pytest.raises(pq_link.TokenRefused, match=match) as refused:
        asyncio.run(pq_link.open_channel(connection, _checker([])))
    assert pq_link.close_code(refused.value) == pq_link.CLOSE_TOKEN_REFUSED


def test_a_silent_agent_without_a_url_token_times_out(monkeypatch):
    monkeypatch.setattr(pq_link, "HANDSHAKE_TIMEOUT_SECONDS", 0.05)
    connection = _connection(TokenAgent(None))
    with pytest.raises(pq_link.TokenRefused, match="sent no connection token"):
        asyncio.run(pq_link.open_channel(connection, _checker([])))


def test_no_url_token_and_no_channel_is_refused():
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    with pytest.raises(pq_channel.ChannelError, match="no connection token") as error:
        asyncio.run(pq_link.open_channel(connection, _checker([])))
    assert pq_link.close_code(error.value) == pq_link.CLOSE_CHANNEL_FAILED


def test_a_url_token_agent_still_connects_plain_without_a_checker():
    connection = _connection(FakeSocket(['{"message_type": "system_info"}']))
    first, _at = asyncio.run(pq_link.open_channel(connection, None))
    assert first == '{"message_type": "system_info"}'


def test_the_checker_validates_against_the_client_address(monkeypatch):
    calls = []
    monkeypatch.setattr(
        pq_link.websocket_security,
        "validate_connection_token",
        lambda token, host: calls.append((token, host)) or (True, "c", ""),
    )
    assert pq_link.token_check("198.51.100.4")("t")[0] is True
    assert calls == [("t", "198.51.100.4")]
