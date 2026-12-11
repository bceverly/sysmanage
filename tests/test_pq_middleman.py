# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""The lab middleman (scripts/lab/pq_middleman.py).

Unit tests for what it reads on the wire, and one end-to-end run per mode:
a websocket client doing the real channel handshake, through the relay over
TLS, to a websockets server answering with the server's own handshake code.
"""

# pylint: disable=protected-access,redefined-outer-name

import asyncio
import contextlib
import json
import pathlib
import ssl
import struct
import sys
import types

import pytest

from backend.security import pq_channel

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts" / "lab"))
import pq_middleman as mitm  # noqa: E402  pylint: disable=wrong-import-position

mldsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.mldsa")
if not pq_channel.supported():
    pytest.skip("no ML-KEM / ML-DSA here", allow_module_level=True)


# ---------------------------------------------------------------- framing


@pytest.mark.parametrize("size", [0, 5, 125, 126, 65535, 65536, 70000])
@pytest.mark.parametrize("mask", [False, True])
def test_frames_round_trip(size, mask):
    payload = bytes(range(256)) * (size // 256) + bytes(size % 256)
    raw = mitm.encode_frame(mitm.OP_TEXT, payload, mask=mask)
    frame, used = mitm.parse_frame(raw + b"next")
    assert used == len(raw)
    assert frame.payload == payload and frame.masked is mask and frame.fin


def test_partial_frames_wait_for_more():
    raw = mitm.encode_frame(mitm.OP_TEXT, b"x" * 300, mask=True)
    for cut in (0, 1, 3, 7, len(raw) - 1):
        assert mitm.parse_frame(raw[:cut]) is None


# ---------------------------------------------------------------- classify


@pytest.mark.parametrize(
    "opcode,payload,kind",
    [
        (mitm.OP_TEXT, b'{"smpq": "client_hello", "v": 1}', "handshake:client_hello"),
        (mitm.OP_TEXT, b'{"smpq_data": "AAAA"}', "sealed"),
        (mitm.OP_TEXT, b'{"message_type": "heartbeat"}', "plaintext:heartbeat"),
        (mitm.OP_TEXT, b'{"smpq_data": "AAAA", "message_type": "x"}', "plaintext:x"),
        (mitm.OP_TEXT, b"[1, 2]", "plaintext"),
        (mitm.OP_TEXT, b"\xff\xfe", "plaintext"),
        (mitm.OP_BINARY, b"\x00", "binary"),
        (mitm.OP_PING, b"", "control"),
        (mitm.OP_CLOSE, b"\x11\x4e", "control"),
    ],
)
def test_classify(opcode, payload, kind):
    assert mitm.classify(opcode, payload) == kind


def test_a_real_sealed_frame_is_sealed_and_tamper_keeps_its_shape():
    session = pq_channel.Session(send_key=b"k" * 32, receive_key=b"k" * 32)
    sealed = session.seal('{"message_type": "command"}').encode()
    assert mitm.classify(mitm.OP_TEXT, sealed) == "sealed"
    altered = mitm.tamper(sealed)
    assert altered != sealed and mitm.classify(mitm.OP_TEXT, altered) == "sealed"
    with pytest.raises(pq_channel.ChannelError):
        pq_channel.Session(send_key=b"k" * 32, receive_key=b"k" * 32).open(
            altered.decode()
        )


# ---------------------------------------------------------------- HTTP heads


def test_upgrade_loses_compression_and_keeps_alive():
    head = (
        b"GET /api/agent/connect HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
        b"Connection: Upgrade\r\nSec-WebSocket-Extensions: permessage-deflate\r\n\r\n"
    )
    out, upgrade, line = mitm.rewrite_request(head)
    assert upgrade and line.startswith("GET /api/agent/connect")
    assert b"permessage-deflate" not in out and b"Connection: Upgrade" in out


def test_ordinary_request_is_one_per_connection():
    head = b"POST /api/agent/auth HTTP/1.1\r\nHost: x\r\nConnection: keep-alive\r\n\r\n"
    out, upgrade, _ = mitm.rewrite_request(head)
    assert not upgrade
    assert b"keep-alive" not in out and out.endswith(b"Connection: close\r\n\r\n")


# ---------------------------------------------------------------- verdicts


def test_observe_fails_on_any_plaintext_and_without_a_channel():
    verdict = mitm.Verdict("observe")
    assert not verdict.passed()[0]
    verdict.saw("server>agent", "handshake:server_finish")
    verdict.saw("agent>server", "sealed")
    assert verdict.passed()[0]
    verdict.saw("agent>server", "plaintext:heartbeat")
    ok, reason = verdict.passed()
    assert not ok and "heartbeat" in reason


def test_substitute_fails_when_the_agent_completes_the_handshake():
    verdict = mitm.Verdict("substitute")
    verdict.substitutes = 1
    assert verdict.passed()[0]
    verdict.client_finish_after_substitute = 1
    assert not verdict.passed()[0]


def test_a_pinned_client_refuses_the_substitute_reply():
    real = mldsa.MLDSA87PrivateKey.generate()
    pin = pq_channel.key_sha256(real.public_key().public_bytes_raw())
    client = pq_channel.ClientHandshake()
    reply = mitm.substitute_reply(client.hello(), mldsa.MLDSA87PrivateKey.generate())
    with pytest.raises(pq_channel.ChannelError, match="not pinned"):
        client.finish(reply, pin)


# ---------------------------------------------------------------- end to end


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    directory = tmp_path_factory.mktemp("mitm")
    mitm.make_certs(directory, ["127.0.0.1", "localhost"])
    return directory


async def _upstream(server_key, inbox):
    """A websockets server answering with the server's own channel code."""
    websockets = pytest.importorskip("websockets")

    async def handler(socket):
        try:
            await _serve_one(socket)
        except websockets.ConnectionClosed:
            pass  # the relay hung up (substitute mode never connects through)

    async def _serve_one(socket):
        handshake = pq_channel.ServerHandshake(server_key)
        await socket.send(handshake.reply(await socket.recv()))
        finish, session = handshake.accept(await socket.recv())
        await socket.send(finish)
        await socket.send(session.seal('{"message_type": "command_ack"}'))
        # A tampered frame ends this connection; the test reads inbox.
        with contextlib.suppress(pq_channel.ChannelError):
            async for frame in socket:
                inbox.append(session.open(frame))

    return await websockets.serve(handler, "127.0.0.1", 0)


async def _agent(port, ca, pin, log):
    """One agent connection through the relay: handshake, send, receive."""
    import websockets  # pylint: disable=import-outside-toplevel

    context = ssl.create_default_context(cafile=str(ca))
    async with websockets.connect(f"wss://127.0.0.1:{port}/ws", ssl=context) as socket:
        client = pq_channel.ClientHandshake()
        await socket.send(client.hello())
        try:
            await socket.send(client.finish(await socket.recv(), pin))
        except pq_channel.ChannelError as error:
            log.append(f"refused: {error}")
            await socket.close(code=4430)
            return
        session = client.complete(await socket.recv())
        await socket.send(session.seal('{"message_type": "heartbeat"}'))
        try:
            log.append(session.open(await asyncio.wait_for(socket.recv(), 5)))
        except pq_channel.ChannelError as error:
            log.append(f"rejected: {error}")
            await socket.close(code=4430, reason="altered")


async def _run(mode, certs, connections):
    server_key = mldsa.MLDSA87PrivateKey.generate()
    pin = pq_channel.key_sha256(server_key.public_key().public_bytes_raw())
    inbox, log = [], []
    upstream = await _upstream(server_key, inbox)
    up_port = upstream.sockets[0].getsockname()[1]
    options = types.SimpleNamespace(
        mode=mode,
        upstream=f"http://127.0.0.1:{up_port}",
        log=str(certs / f"{mode}.jsonl"),
        substitute_key=mldsa.MLDSA87PrivateKey.generate(),
    )
    verdict = mitm.Verdict(mode)
    relay = mitm.Relay(options, verdict)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certs / "relay.crt", certs / "relay.key")
    server = await asyncio.start_server(relay.handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    for _ in range(connections):
        await _agent(port, certs / "ca.crt", pin, log)
        await asyncio.sleep(0.2)
    server.close()
    upstream.close()
    relay.close()
    return verdict, inbox, log


def test_observe_sees_only_sealed_frames(certs):
    verdict, inbox, log = asyncio.run(_run("observe", certs, 1))
    assert verdict.passed()[0], verdict.passed()[1]
    assert inbox == ['{"message_type": "heartbeat"}']
    assert log == ['{"message_type": "command_ack"}']


def test_inject_is_rejected_both_ways(certs):
    verdict, _, log = asyncio.run(_run("inject", certs, 2))
    assert verdict.injected == ["ws1:plaintext-command", "ws2:tampered-sealed"]
    assert all(entry.startswith("rejected") for entry in log), log
    assert [c.split()[0] for c in verdict.agent_closes] == ["4430", "4430"]
    assert verdict.passed()[0], verdict.passed()[1]


def test_substitute_is_refused_by_a_pinned_agent(certs):
    verdict, inbox, log = asyncio.run(_run("substitute", certs, 1))
    assert inbox == [] and log and "not pinned" in log[0]
    assert verdict.passed()[0], verdict.passed()[1]


def test_close_codes_are_read_from_the_agent():
    frame = mitm.Frame(True, mitm.OP_CLOSE, struct.pack("!H", 4430) + b"x", True)
    verdict = mitm.Verdict("inject")
    relay = types.SimpleNamespace(
        verdict=verdict, options=types.SimpleNamespace(mode="observe")
    )
    relay.event = lambda **_: None
    asyncio.run(
        mitm.Relay._one_frame(
            relay, 1, "agent>server", frame, b"", None, {"open": True}
        )
    )
    assert verdict.agent_closes == ["4430 x"]
    assert json.loads(json.dumps(verdict.counts)) == {"agent>server control": 1}


def test_a_request_body_reaches_the_server(certs):
    """POST bodies (registration) cross the relay; it once waited for the
    response before sending the body, and both sides waited forever."""

    async def scenario():
        seen = []

        async def upstream(reader, writer):
            head = await reader.readuntil(b"\r\n\r\n")
            length = int(head.split(b"Content-Length: ")[1].split(b"\r\n")[0])
            seen.append(await reader.readexactly(length))
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
            )
            await writer.drain()
            writer.close()

        up = await asyncio.start_server(upstream, "127.0.0.1", 0)
        options = types.SimpleNamespace(
            mode="observe",
            upstream=f"http://127.0.0.1:{up.sockets[0].getsockname()[1]}",
            log=str(certs / "post.jsonl"),
        )
        relay = mitm.Relay(options, mitm.Verdict("observe"))
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(certs / "relay.crt", certs / "relay.key")
        server = await asyncio.start_server(relay.handle, "127.0.0.1", 0, ssl=context)
        client = ssl.create_default_context(cafile=str(certs / "ca.crt"))
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", server.sockets[0].getsockname()[1], ssl=client
        )
        writer.write(
            b"POST /api/host/register HTTP/1.1\r\nHost: x\r\n"
            b'Content-Length: 7\r\n\r\n{"a":1}'
        )
        await writer.drain()
        answer = await asyncio.wait_for(reader.read(), 5)
        writer.close()
        server.close()
        up.close()
        relay.close()
        return seen, answer

    seen, answer = asyncio.run(scenario())
    assert seen == [b'{"a":1}'] and answer.endswith(b"ok")


# ---------------------------------------------------------------- force-poll


@pytest.mark.parametrize(
    "head,body,expected",
    [
        (
            b"POST /a HTTP/1.1\r\nAuthorization: Bearer x\r\n",
            b"",
            ["header Authorization"],
        ),
        (b"POST /a HTTP/1.1\r\nX-Host-Token: \r\n", b"", []),
        (
            b"HTTP/1.1 200 OK\r\n",
            b'{"connection_token": "x"}',
            ["field connection_token"],
        ),
        (
            b"POST /a HTTP/1.1\r\n",
            b'{"messages": [{"message_type": "heartbeat", "data": {"host_token": 1}}]}',
            ["field host_token", "plaintext message_type"],
        ),
        (b"POST /a HTTP/1.1\r\n", b'{"kid": "k", "ct": "AAAA", "sealed": "BBBB"}', []),
        (b"POST /a HTTP/1.1\r\n", b"\xff not json", []),
    ],
)
def test_inspect_exchange(head, body, expected):
    assert mitm.inspect_exchange(head, body) == expected


def test_force_poll_verdicts():
    verdict = mitm.Verdict("force-poll")
    assert not verdict.passed()[0]  # never polled
    verdict.polled("/api/agent/poll-sealed", [])
    assert verdict.passed()[0]
    verdict.polled("/api/agent/poll-sealed", ["field host_token"])
    assert not verdict.passed()[0]
    refused = mitm.Verdict("force-poll")
    refused.no_poll_key = True
    refused.polled("/api/agent/pq-poll-key", [])
    assert refused.passed()[0]
    refused.polled("/api/agent/poll", ["header Authorization"])
    assert not refused.passed()[0]


async def _force_poll_run(certs, no_poll_key):
    async def upstream(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        await reader.readexactly(mitm._content_length(head))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 16\r\nConnection: close\r\n\r\n"
            b'{"sealed": "QQ"}'
        )
        await writer.drain()
        writer.close()

    up = await asyncio.start_server(upstream, "127.0.0.1", 0)
    options = types.SimpleNamespace(
        mode="force-poll",
        no_poll_key=no_poll_key,
        upstream=f"http://127.0.0.1:{up.sockets[0].getsockname()[1]}",
        log=str(certs / "force-poll.jsonl"),
    )
    verdict = mitm.Verdict("force-poll")
    verdict.no_poll_key = no_poll_key
    relay = mitm.Relay(options, verdict)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(certs / "relay.crt", certs / "relay.key")
    server = await asyncio.start_server(relay.handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    client = ssl.create_default_context(cafile=str(certs / "ca.crt"))
    answers = []
    for request in (
        b"GET /api/agent/connect HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
        b"Connection: Upgrade\r\n\r\n",
        b"GET /api/agent/pq-poll-key HTTP/1.1\r\nHost: x\r\n\r\n",
        b"POST /api/agent/poll-sealed HTTP/1.1\r\nHost: x\r\nContent-Length: 13\r\n"
        b'\r\n{"ct": "AAA"}',
    ):
        reader, writer = await asyncio.open_connection("127.0.0.1", port, ssl=client)
        writer.write(request)
        await writer.drain()
        answers.append((await asyncio.wait_for(reader.read(), 5)).split(b"\r\n")[0])
        writer.close()
    server.close()
    up.close()
    relay.close()
    return verdict, answers


def test_force_poll_refuses_websockets_and_relays_sealed_polls(certs):
    verdict, answers = asyncio.run(_force_poll_run(certs, no_poll_key=False))
    assert answers[0] == b"HTTP/1.1 403 Forbidden"
    assert answers[1:] == [b"HTTP/1.1 200 OK", b"HTTP/1.1 200 OK"]
    assert verdict.passed()[0], verdict.passed()[1]


def test_force_poll_can_withhold_the_poll_key(certs):
    _, answers = asyncio.run(_force_poll_run(certs, no_poll_key=True))
    assert answers[1] == b"HTTP/1.1 404 Not Found"
