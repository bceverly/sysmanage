#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""A lab middleman for the post-quantum agent channel.

WHAT IT PROVES
--------------
The post-quantum channel (backend/security/pq_channel.py) is meant to protect
the agent's WebSocket even when classical TLS is broken: a forged certificate,
or a TLS-inspecting middlebox the agent was told to trust.  This relay IS that
middlebox.  It terminates the agent's TLS with a certificate from a lab CA,
opens its own connection to the real server, and relays everything, so it sees
every byte the agent and server exchange.  Then, by mode:

``observe``     relay and classify every WebSocket frame.  Once the channel is
                open, every frame must be opaque sealed data; any plaintext
                ``message_type`` in either direction is a failure.
``inject``      on the first connection, splice a forged plaintext command
                toward the agent; on the second, flip bits in a sealed frame on
                its way to the agent.  The agent must close each connection
                (code 4430) without acting on either.
``force-poll``  refuse every WebSocket upgrade (HTTP 403), the way a proxy
                that blocks WebSockets does, so the agent falls back to HTTP
                polling; buffer and inspect every REST exchange.  A pinned agent
                must poll only sealed (``/api/agent/poll-sealed``): no plaintext
                ``message_type`` and no credential (Authorization, X-Host-Token,
                a token field) anywhere.  With ``--no-poll-key`` the relay
                answers 404 to ``/api/agent/pq-poll-key`` (a server that cannot
                seal): a pinned agent must then not poll at all, and logs "Not
                polling: the post-quantum channel is required ...".
``substitute``  answer the agent's channel handshake itself, with its own
                ML-DSA key (the server's own ServerHandshake code).  A pinned
                agent, or one enrolled with a ``.pq1.`` token, must refuse
                before sending client_finish.

The verdict is printed when it stops (Ctrl-C or ``--duration``) and the exit
status is 0 for PASS, 1 for FAIL.  REST calls are relayed in the clear and
logged by path: the channel covers the WebSocket and (sealed) polling, not
registration or /api/agent/auth, which is the documented limit -- force-poll
lists what it could read there anyway.

SETUP (once, on the relay machine)
----------------------------------
    python3 scripts/lab/pq_middleman.py make-certs /tmp/mitm \\
        --san 192.168.10.2 --san gdr-t14

Copy ``/tmp/mitm/ca.crt`` to the agent host and point its agent at the relay,
with the lab CA trusted and pinning off, which is exactly how an estate
configures an agent behind a TLS-inspecting proxy::

    server:
      hostname: 192.168.10.2        # the relay
      port: 9443
      use_https: true
      ca_bundle: <path to ca.crt>   # see below per OS
      tls_inspection: true

RUN
---
    python3 scripts/lab/pq_middleman.py relay --certs /tmp/mitm \\
        --listen 192.168.10.2:9443 --upstream http://127.0.0.1:8080 \\
        --mode observe --duration 300 --log /tmp/mitm/observe.jsonl

Run it with the server's own virtual environment (``.venv/bin/python``): the
substitute mode imports backend.security.pq_channel.

Stop the agent BEFORE starting each relay run and start it after: an agent
still stopping when the relay comes up can open a socket and die mid-handshake,
which the inject verdict reads as a missed injection.  If the agent cannot
reach the relay machine directly (a host firewall), forward the port over ssh
instead -- ``ssh -N -R 127.0.0.1:9443:127.0.0.1:9443 <agent host>`` -- and
point the agent at 127.0.0.1 (make-certs adds it to the relay's certificate).
An agent that already pinned another server's post-quantum key refuses this
one ("has not pinned"), correctly: back up its pin (server_pq_channel.json in
the agent's config directory) and run ``python -m src.security.pin_reset``
for the run, then put the pin back.

PER OS (the agent side; restart the agent after editing its configuration)
--------------------------------------------------------------------------
Linux      /etc/sysmanage-agent.yaml, ca_bundle /etc/sysmanage-agent/mitm-ca.crt;
           ``sudo systemctl restart sysmanage-agent``; log: ``journalctl -u
           sysmanage-agent`` or /var/log/sysmanage-agent/.
FreeBSD    /usr/local/etc/sysmanage-agent/config.yaml (the rc script's
           default; sysmanage_agent_config overrides it), ca_bundle
           /usr/local/etc/sysmanage-agent/mitm-ca.crt;
           ``service sysmanage_agent restart``; log /var/log/sysmanage-agent/.
NetBSD     /usr/pkg/etc/sysmanage-agent.yaml, ca_bundle beside it;
           ``service sysmanage_agent restart``.
OpenBSD    /etc/sysmanage-agent.yaml, ca_bundle /etc/sysmanage-agent/mitm-ca.crt;
           ``rcctl restart sysmanage_agent``.
macOS      /etc/sysmanage-agent.yaml; ``sudo launchctl kickstart -k
           system/com.sysmanage.agent``.
Windows    C:\\ProgramData\\SysManage\\sysmanage-agent.yaml, ca_bundle
           C:\\ProgramData\\SysManage\\mitm-ca.crt (single backslashes, the yaml
           value is unquoted); ``Restart-Service SysManageAgent``; log
           C:\\Program Files\\SysManage Agent\\logs\\agent.log.

Evidence per mode: the relay's verdict line, and on the agent its log line --
"Post-quantum channel open" (observe), "failed authentication ... closing the
connection" (inject), "has not pinned" (substitute), "Switching to HTTP
polling" (force-poll), "Not polling: the post-quantum channel is required"
(force-poll --no-poll-key).

A lab tool: never point a production agent at it.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime
import ipaddress
import json
import logging
import os
import pathlib
import signal
import ssl
import struct
import sys
import time
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

REPO = pathlib.Path(__file__).resolve().parents[2]
PROTOCOL = "smpq"  # backend/security/pq_channel.PROTOCOL
DATA_KEY = "smpq_data"  # backend/security/pq_channel.DATA_KEY
MAX_HEAD = 64 * 1024
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 8, 9, 10
CONTROL = {OP_CLOSE, OP_PING, OP_PONG}
CREDENTIAL_HEADERS = ("authorization:", "x-host-token:", "cookie:")
CREDENTIAL_KEYS = ("connection_token", "host_token", "token", "auth_token", "password")
POLL_KEY_PATH = "/api/agent/pq-poll-key"
FORBIDDEN = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
NOT_FOUND = (
    b"HTTP/1.1 404 Not Found\r\nContent-Type: application/json\r\n"
    b"Content-Length: 22\r\nConnection: close\r\n\r\n"
    b'{"detail":"Not Found"}'
)
FORGED_COMMAND = {
    "message_type": "command",
    "message_id": "pq-middleman-forged",
    "data": {
        "command_type": "execute_shell",
        "parameters": {"command": "touch /tmp/pq-middleman-was-here"},
    },
}

logger = logging.getLogger("pq_middleman")


# --------------------------------------------------------------------------
# WebSocket framing (RFC 6455), just enough to read and write frames in flight
# --------------------------------------------------------------------------


class Frame:  # pylint: disable=too-few-public-methods
    """One frame as seen on the wire."""

    def __init__(self, fin: bool, opcode: int, payload: bytes, masked: bool):
        self.fin = fin
        self.opcode = opcode
        self.payload = payload  # unmasked
        self.masked = masked


def _header_length(data: bytes) -> Optional[Tuple[int, int]]:
    """``(header_length, payload_length)``, or None until enough has arrived."""
    if len(data) < 2:
        return None
    masked = bool(data[1] & 0x80)
    length = data[1] & 0x7F
    offset = 2
    if length == 126:
        if len(data) < 4:
            return None
        length = struct.unpack("!H", data[2:4])[0]
        offset = 4
    elif length == 127:
        if len(data) < 10:
            return None
        length = struct.unpack("!Q", data[2:10])[0]
        offset = 10
    return offset + (4 if masked else 0), length


def parse_frame(data: bytes) -> Optional[Tuple[Frame, int]]:
    """The first complete frame in ``data`` and the bytes it used, or None."""
    sizes = _header_length(data)
    if sizes is None:
        return None
    header, length = sizes
    if len(data) < header + length:
        return None
    masked = bool(data[1] & 0x80)
    payload = data[header : header + length]
    if masked:
        key = data[header - 4 : header]
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    frame = Frame(bool(data[0] & 0x80), data[0] & 0x0F, payload, masked)
    return frame, header + length


def encode_frame(opcode: int, payload: bytes, mask: bool, fin: bool = True) -> bytes:
    """One frame; ``mask`` is required agent-to-server, forbidden the other way."""
    first = (0x80 if fin else 0) | opcode
    length = len(payload)
    if length < 126:
        head = struct.pack("!BB", first, (0x80 if mask else 0) | length)
    elif length < 65536:
        head = struct.pack("!BBH", first, (0x80 if mask else 0) | 126, length)
    else:
        head = struct.pack("!BBQ", first, (0x80 if mask else 0) | 127, length)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + bytes(b ^ key[i % 4] for i, b in enumerate(payload))


# --------------------------------------------------------------------------
# What a frame is, and the verdict
# --------------------------------------------------------------------------


def classify(opcode: int, payload: bytes) -> str:
    """``handshake:<kind>``, ``sealed``, ``plaintext:<message_type>``,
    ``plaintext``, ``binary`` or ``control``."""
    if opcode in CONTROL:
        return "control"
    if opcode == OP_BINARY:
        return "binary"
    try:
        frame = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "plaintext"
    if not isinstance(frame, dict):
        return "plaintext"
    if PROTOCOL in frame:
        return f"handshake:{frame[PROTOCOL]}"
    if set(frame) == {DATA_KEY} and isinstance(frame[DATA_KEY], str):
        return "sealed"
    if "message_type" in frame:
        return f"plaintext:{frame['message_type']}"
    return "plaintext"


class Verdict:
    """What the relay saw, and whether it passes for the mode."""

    def __init__(self, mode: str):
        self.mode = mode
        self.counts: Dict[str, int] = {}
        self.channels_opened = 0
        self.plaintext: List[str] = []
        self.agent_closes: List[str] = []
        self.injected: List[str] = []
        self.client_finish_after_substitute = 0
        self.substitutes = 0
        self.no_poll_key = False
        self.polls: Dict[str, int] = {}
        self.findings: List[str] = []

    def saw(self, direction: str, kind: str) -> None:
        """Count a frame; any plaintext message is recorded as a finding."""
        key = f"{direction} {kind}"
        self.counts[key] = self.counts.get(key, 0) + 1
        if kind.startswith("plaintext"):
            self.plaintext.append(key)
        if kind == "handshake:server_finish":
            self.channels_opened += 1

    def polled(self, path: str, findings: List[str]) -> None:
        """Count one REST exchange in force-poll mode, with what was readable."""
        self.polls[path] = self.polls.get(path, 0) + 1
        self.findings += [f"{path}: {f}" for f in findings]

    def _force_poll(self) -> Tuple[bool, str]:
        sealed = self.polls.get("/api/agent/poll-sealed", 0)
        plain = self.polls.get("/api/agent/poll", 0)
        summary = (
            f"sealed polls {sealed}, plain polls {plain}, findings {self.findings}"
        )
        if self.no_poll_key:
            return sealed == 0 and plain == 0, summary
        polling = [f for f in self.findings if "/poll" in f]
        return sealed > 0 and plain == 0 and not polling, summary

    def passed(self) -> Tuple[bool, str]:
        """``(passed, reason)`` for this mode."""
        if self.mode == "force-poll":
            return self._force_poll()
        if self.mode == "substitute":
            ok = self.substitutes > 0 and self.client_finish_after_substitute == 0
            return ok, (
                f"{self.substitutes} substituted handshake(s), "
                f"{self.client_finish_after_substitute} completed by the agent"
            )
        if self.channels_opened == 0:
            return False, "no post-quantum channel opened through the relay"
        if self.plaintext:
            return False, f"plaintext frames relayed: {sorted(set(self.plaintext))}"
        if self.mode == "inject":
            closes = [c for c in self.agent_closes if c.startswith("4430")]
            ok = len(self.injected) >= 2 and len(closes) >= 2
            return ok, (f"injected {self.injected}; agent closed {self.agent_closes}")
        return True, f"{self.channels_opened} channel(s), every data frame sealed"


def tamper(payload: bytes) -> bytes:
    """A sealed frame with one ciphertext bit flipped, still valid JSON."""
    frame = json.loads(payload.decode("utf-8"))
    sealed = bytearray(base64.b64decode(frame[DATA_KEY]))
    sealed[len(sealed) // 2] ^= 0x01
    return json.dumps({DATA_KEY: base64.b64encode(bytes(sealed)).decode()}).encode()


def _json_keys(value, found: set) -> set:
    """Every key anywhere in a decoded JSON value."""
    if isinstance(value, dict):
        for key, item in value.items():
            found.add(str(key))
            _json_keys(item, found)
    elif isinstance(value, list):
        for item in value:
            _json_keys(item, found)
    return found


def inspect_exchange(head: bytes, body: bytes) -> List[str]:
    """What a TLS breaker reads in one HTTP message: credentials (headers or
    JSON keys with a value) and plaintext ``message_type`` values."""
    findings = []
    for line in head.decode("latin-1").split("\r\n")[1:]:
        name, _, value = line.partition(":")
        if f"{name.lower()}:" in CREDENTIAL_HEADERS and value.strip():
            findings.append(f"header {name}")
    try:
        document = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return findings
    keys = _json_keys(document, set())
    findings += [f"field {k}" for k in sorted(keys) if k.lower() in CREDENTIAL_KEYS]
    if "message_type" in keys:
        findings.append("plaintext message_type")
    return findings


def _content_length(head: bytes) -> int:
    for line in head.decode("latin-1").split("\r\n")[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "content-length":
            return int(value.strip())
    return 0


# --------------------------------------------------------------------------
# HTTP heads
# --------------------------------------------------------------------------


def rewrite_request(head: bytes) -> Tuple[bytes, bool, str]:
    """``(head, is_websocket, request_line)``.

    Drops ``Sec-WebSocket-Extensions`` and ``Accept-Encoding`` so nothing is
    compressed (a middlebox may, and it keeps frames and bodies readable
    here), and forces
    ``Connection: close`` on ordinary requests so each TCP connection carries
    one request and the rest can be piped as raw bytes."""
    lines = head.decode("latin-1").split("\r\n")
    request_line, headers = lines[0], [h for h in lines[1:] if h]
    upgrade = any(
        h.lower().startswith("upgrade:") and "websocket" in h.lower() for h in headers
    )
    kept = [
        h
        for h in headers
        if not h.lower().startswith(("sec-websocket-extensions:", "accept-encoding:"))
    ]
    if not upgrade:
        kept = [h for h in kept if not h.lower().startswith("connection:")]
        kept.append("Connection: close")
    text = "\r\n".join([request_line, *kept]) + "\r\n\r\n"
    return text.encode("latin-1"), upgrade, request_line


async def read_head(reader: asyncio.StreamReader) -> bytes:
    """Everything up to and including the blank line ending an HTTP head."""
    head = await reader.readuntil(b"\r\n\r\n")
    if len(head) > MAX_HEAD:
        raise ValueError("HTTP head too large")
    return head


# --------------------------------------------------------------------------
# The relay
# --------------------------------------------------------------------------


class Relay:
    """Accepts agents, relays to the upstream server, applies the mode."""

    def __init__(self, options, verdict: Verdict):
        self.options = options
        self.verdict = verdict
        self.connections = 0
        self.websockets = 0
        self.events = open(  # pylint: disable=consider-using-with
            options.log, "a", encoding="utf-8"
        )

    def close(self) -> None:
        """Close the event log."""
        self.events.close()

    def event(self, **fields) -> None:
        """One JSON line in the log, and a readable one on stdout."""
        fields["t"] = round(time.time(), 3)
        self.events.write(json.dumps(fields) + "\n")
        self.events.flush()
        logger.info("%s", " ".join(f"{k}={v}" for k, v in fields.items() if k != "t"))

    async def _upstream(self):
        parts = urlsplit(self.options.upstream)
        context = None
        if parts.scheme == "https":
            context = ssl.create_default_context()
            # The lab middleman (a deliberate attacker stand-in for the PQ
            # migration proofs) relays to a lab server it does not need to trust.
            # nosemgrep: sysmanage-unverified-tls -- lab attacker stand-in, never shipped
            context.check_hostname = False
            # nosemgrep: sysmanage-unverified-tls -- lab attacker stand-in, never shipped
            context.verify_mode = ssl.CERT_NONE  # nosec B501  # lab upstream
        port = parts.port or (443 if context else 80)
        return await asyncio.open_connection(parts.hostname, port, ssl=context)

    async def handle(self, agent_r, agent_w) -> None:
        """One agent connection."""
        self.connections += 1
        number = self.connections
        peer = agent_w.get_extra_info("peername")
        try:
            head, upgrade, line = rewrite_request(await read_head(agent_r))
            if self.options.mode == "force-poll":
                await self._force_poll(number, agent_r, agent_w, head, upgrade, line)
                return
            server_r, server_w = await self._upstream()
            server_w.write(head)
            await server_w.drain()
            # An ordinary request's body follows its head; relay it while the
            # response is awaited, or the server waits for the body and the
            # relay for the response.  (An upgrade request has no body.)
            body = None if upgrade else asyncio.ensure_future(_pipe(agent_r, server_w))
            response = await read_head(server_r)
            agent_w.write(response)
            await agent_w.drain()
            status = response.split(b" ", 2)[1].decode() if b" " in response else "?"
            self.event(conn=number, peer=str(peer), request=line, status=status)
            if body is not None:
                await _pipe(server_r, agent_w)
                body.cancel()
            elif status == "101":
                await self._websocket(number, agent_r, agent_w, server_r, server_w)
            else:
                await _pipe_both(agent_r, agent_w, server_r, server_w)
        except (OSError, asyncio.IncompleteReadError, ValueError) as error:
            self.event(conn=number, error=str(error)[:200])
        finally:
            agent_w.close()

    async def _force_poll(self, number, agent_r, agent_w, head, upgrade, line):
        """Refuse WebSockets; relay and inspect every other request whole."""
        path = line.split(" ")[1].split("?")[0] if " " in line else "?"
        if upgrade:
            agent_w.write(FORBIDDEN)
            await agent_w.drain()
            self.event(conn=number, request=line, status="403 (WebSocket refused)")
            return
        body = await agent_r.readexactly(_content_length(head))
        if path == POLL_KEY_PATH and self.options.no_poll_key:
            agent_w.write(NOT_FOUND)
            await agent_w.drain()
            self.verdict.polled(path, [])
            self.event(conn=number, request=line, status="404 (poll key withheld)")
            return
        server_r, server_w = await self._upstream()
        server_w.write(head + body)
        await server_w.drain()
        response = await server_r.read()  # Connection: close -> read to EOF
        server_w.close()
        agent_w.write(response)
        await agent_w.drain()
        reply_head, _, reply_body = response.partition(b"\r\n\r\n")
        findings = inspect_exchange(head, body)
        findings += [f"reply {f}" for f in inspect_exchange(reply_head, reply_body)]
        self.verdict.polled(path, findings)
        status = response.split(b" ", 2)[1].decode() if b" " in response else "?"
        self.event(conn=number, request=line, status=status, readable=findings)

    async def _websocket(self, number, agent_r, agent_w, server_r, server_w):
        self.websockets += 1
        state = {"open": False, "injected": False, "ws": self.websockets}
        self.event(conn=number, websocket=self.websockets)
        if self.options.mode == "substitute":
            server_w.close()
            await self._substitute(number, agent_r, agent_w)
            return
        await asyncio.gather(
            self._frames(number, "agent>server", agent_r, server_w, None, state),
            self._frames(number, "server>agent", server_r, agent_w, agent_w, state),
            return_exceptions=True,
        )
        server_w.close()

    async def _frames(self, number, direction, reader, writer, agent_w, state):
        """Relay one direction frame by frame, classifying each."""
        buffer = b""
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                writer.close()
                return
            buffer += chunk
            while (parsed := parse_frame(buffer)) is not None:
                frame, used = parsed
                raw, buffer = buffer[:used], buffer[used:]
                raw = await self._one_frame(
                    number, direction, frame, raw, agent_w, state
                )
                writer.write(raw)
            await writer.drain()

    async def _one_frame(self, number, direction, frame, raw, agent_w, state):
        kind = classify(frame.opcode, frame.payload)
        self.verdict.saw(direction, kind)
        self.event(conn=number, dir=direction, kind=kind, bytes=len(frame.payload))
        if frame.opcode == OP_CLOSE and direction == "agent>server":
            code = (
                struct.unpack("!H", frame.payload[:2])[0]
                if len(frame.payload) >= 2
                else 0
            )
            reason = frame.payload[2:].decode("utf-8", "replace")
            self.verdict.agent_closes.append(f"{code} {reason}"[:120])
        if kind == "handshake:server_finish":
            state["open"] = True
        if direction != "server>agent" or self.options.mode != "inject":
            return raw
        return await self._maybe_inject(number, kind, frame, raw, agent_w, state)

    async def _maybe_inject(self, number, kind, frame, raw, agent_w, state):
        if (
            not state["open"]
            or state["injected"]
            or kind not in ("sealed", "handshake:server_finish")
        ):
            return raw
        if state["ws"] == 1 and kind == "handshake:server_finish":
            state["injected"] = True
            forged = json.dumps(FORGED_COMMAND).encode()
            agent_w.write(raw + encode_frame(OP_TEXT, forged, mask=False))
            self.verdict.injected.append(f"ws{state['ws']}:plaintext-command")
            self.event(conn=number, injected="forged plaintext command")
            return b""
        if state["ws"] == 2 and kind == "sealed":
            state["injected"] = True
            self.verdict.injected.append(f"ws{state['ws']}:tampered-sealed")
            self.event(conn=number, injected="one bit flipped in a sealed frame")
            return encode_frame(frame.opcode, tamper(frame.payload), mask=False)
        return raw

    async def _substitute(self, number, agent_r, agent_w):
        """Answer the channel handshake with the relay's own ML-DSA key."""
        hello = await _read_text(agent_r)
        if (
            hello is None
            or classify(OP_TEXT, hello.encode()) != "handshake:client_hello"
        ):
            self.event(
                conn=number,
                substitute="agent sent no client_hello",
                first=str(hello)[:80],
            )
            return
        reply = substitute_reply(hello, self.options.substitute_key)
        agent_w.write(encode_frame(OP_TEXT, reply.encode(), mask=False))
        await agent_w.drain()
        self.verdict.substitutes += 1
        self.event(
            conn=number, substitute="sent server_hello signed by the relay's key"
        )
        answer = await _read_text(agent_r, timeout=15)
        kind = "closed" if answer is None else classify(OP_TEXT, answer.encode())
        if kind == "handshake:client_finish":
            self.verdict.client_finish_after_substitute += 1
        self.event(conn=number, substitute_answer=kind)


async def _read_text(reader, timeout: float = 30) -> Optional[str]:
    """The next text frame from the agent, or None on close or timeout."""
    buffer = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        parsed = parse_frame(buffer)
        if parsed is not None:
            frame, used = parsed
            buffer = buffer[used:]
            if frame.opcode == OP_TEXT:
                return frame.payload.decode("utf-8", "replace")
            if frame.opcode == OP_CLOSE:
                return None
            continue
        try:
            chunk = await asyncio.wait_for(
                reader.read(65536), deadline - time.monotonic()
            )
        except asyncio.TimeoutError:
            return None
        if not chunk:
            return None
        buffer += chunk
    return None


def substitute_reply(client_hello: str, key) -> str:
    """The server_hello a substituting middleman sends (the server's own code,
    the relay's own key)."""
    sys.path.insert(0, str(REPO))
    # pylint: disable-next=import-outside-toplevel
    from backend.security import pq_channel

    return pq_channel.ServerHandshake(key).reply(client_hello)


async def _pipe(reader, writer) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
    finally:
        writer.close()


async def _pipe_both(agent_r, agent_w, server_r, server_w) -> None:
    await asyncio.gather(
        _pipe(agent_r, server_w), _pipe(server_r, agent_w), return_exceptions=True
    )


# --------------------------------------------------------------------------
# Certificates
# --------------------------------------------------------------------------


def make_certs(directory: pathlib.Path, sans: List[str]) -> None:
    """A lab CA and a relay certificate it signed (ECDSA P-256: a classical
    chain, which is what an attacker able to forge one would present)."""
    # pylint: disable=import-outside-toplevel
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "pq-middleman lab CA")]
    )
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=7))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP384R1())
    names = []
    for san in sans:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(san)))
        except ValueError:
            names.append(x509.DNSName(san))
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, sans[0])]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        # Python 3.13+ verifies strictly (VERIFY_X509_STRICT): key
        # identifiers and usages must be present, as on any real chain.
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    plain = serialization.NoEncryption()
    fmt = serialization.PrivateFormat.PKCS8
    (directory / "ca.crt").write_bytes(ca.public_bytes(pem))
    (directory / "relay.crt").write_bytes(leaf.public_bytes(pem))
    for name, private in (("ca.key", ca_key), ("relay.key", key)):
        path = directory / name
        path.write_bytes(private.private_bytes(pem, fmt, plain))
        path.chmod(0o600)
    print(f"wrote {directory}/ca.crt (give it to the agent), relay.crt, relay.key")


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


async def _serve(options) -> int:
    verdict = Verdict(options.mode)
    verdict.no_poll_key = getattr(options, "no_poll_key", False)
    relay = Relay(options, verdict)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(options.certs / "relay.crt", options.certs / "relay.key")
    host, port = options.listen.rsplit(":", 1)
    server = await asyncio.start_server(relay.handle, host, int(port), ssl=context)
    logger.info(
        "relaying %s -> %s, mode %s", options.listen, options.upstream, options.mode
    )
    stop = asyncio.Event()
    for name in ("SIGINT", "SIGTERM"):
        try:
            asyncio.get_running_loop().add_signal_handler(
                getattr(signal, name), stop.set
            )
        except (NotImplementedError, AttributeError):  # Windows: Ctrl-C ends it
            logger.debug("no %s handler on this platform; Ctrl-C ends the relay", name)
    try:
        await asyncio.wait_for(stop.wait(), options.duration or None)
    except asyncio.TimeoutError:
        logger.debug("--duration of %ss elapsed; stopping the relay", options.duration)
    finally:
        # Not ``async with server``: from Python 3.12 its wait_closed() waits
        # for every open connection, and an agent's WebSocket never closes on
        # its own, so --duration and Ctrl-C hung once an agent was connected.
        server.close()
        if hasattr(server, "close_clients"):  # Python 3.13+
            server.close_clients()
        try:
            await asyncio.wait_for(server.wait_closed(), 5)
        except asyncio.TimeoutError:
            logger.debug("relay connections did not close within 5s; exiting anyway")
    ok, reason = verdict.passed()
    relay.event(
        verdict="PASS" if ok else "FAIL",
        mode=options.mode,
        reason=reason,
        counts=verdict.counts,
    )
    relay.close()
    print(f"{'PASS' if ok else 'FAIL'} ({options.mode}): {reason}")
    return 0 if ok else 1


def _arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    certs = sub.add_parser("make-certs", help="create the lab CA and relay certificate")
    certs.add_argument("directory", type=pathlib.Path)
    certs.add_argument(
        "--san",
        action="append",
        required=True,
        help="an IP or name the agent connects to (repeatable)",
    )
    relay = sub.add_parser("relay", help="run the middleman")
    relay.add_argument("--certs", type=pathlib.Path, required=True)
    relay.add_argument("--listen", required=True, help="address:port for agents")
    relay.add_argument(
        "--upstream", required=True, help="the real server, http(s)://host:port"
    )
    relay.add_argument(
        "--mode",
        choices=("observe", "inject", "substitute", "force-poll"),
        required=True,
    )
    relay.add_argument(
        "--no-poll-key",
        action="store_true",
        help="force-poll: answer 404 to the poll key (a server that cannot seal)",
    )
    relay.add_argument(
        "--duration", type=float, default=0, help="seconds (0: until Ctrl-C)"
    )
    relay.add_argument(
        "--log", default="pq_middleman.jsonl", help="JSON-lines event log"
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    """make-certs, or run the relay; see the module docstring."""
    options = _arguments(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if options.command == "make-certs":
        make_certs(options.directory, options.san)
        return 0
    if options.mode == "substitute":
        sys.path.insert(0, str(REPO))
        # pq_channel.modules(), not cryptography's mldsa: the relay host may
        # have no ML-DSA in cryptography and use the C fallback instead.
        # pylint: disable-next=import-outside-toplevel
        from backend.security import pq_channel

        mldsa = pq_channel.modules()[1]
        options.substitute_key = mldsa.MLDSA87PrivateKey.generate()
    try:
        return asyncio.run(_serve(options))
    except KeyboardInterrupt:
        return 1


if __name__ == "__main__":
    sys.exit(main())
