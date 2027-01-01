#!/usr/bin/env python3
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Which TLS key exchange a Python negotiates: the proof that the server's
pinned Python is post-quantum on the machine it runs on (ROADMAP 28.18).

Python's ssl module (3.12) cannot name the negotiated group, so this reads
it off the wire: a TLS 1.3 server (run by --server-python, which must link
OpenSSL 3.5+ so it can choose X25519MLKEM768), a relay in between that
reads the server's ServerHello, and a client in THIS interpreter.  Both
sides use their library's default group list, as the server's own outbound
clients do.

    python3 server_python_pq_probe.py --server-python /opt/sysmanage/python/bin/python3 \\
        --cert c.pem --key k.pem --expect X25519MLKEM768

prints one JSON line (the group, this Python, its OpenSSL, the machine) and
exits 1 when --expect names another group.  stdlib only, Python 3.9+.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

GROUPS = {
    0x0017: "secp256r1",
    0x0018: "secp384r1",
    0x0019: "secp521r1",
    0x001D: "X25519",
    0x001E: "X448",
    0x11EB: "SecP256r1MLKEM768",
    0x11EC: "X25519MLKEM768",
    0x11ED: "SecP384r1MLKEM1024",
}
KEY_SHARE = 0x0033
HELLO_RETRY = bytes.fromhex(
    "cf21ad74e59a6111be1d8c021e65b891c2a211167abb8c5e079e09e2c8a8339c"
)


def server_hello_group(data: bytes) -> str | None:
    """The key_share group of the first ServerHello in data (TLS records as
    the server sent them), or None when there is none (TLS 1.2, a
    HelloRetryRequest only, or too few bytes)."""
    pos = 0
    while pos + 5 <= len(data):
        kind, length = data[pos], int.from_bytes(data[pos + 3 : pos + 5], "big")
        body = data[pos + 5 : pos + 5 + length]
        pos += 5 + length
        if kind != 0x16 or len(body) < 4 or body[0] != 0x02:
            continue
        group = _key_share(body[4:])
        if group is not None:
            return group
    return None


def _key_share(hello: bytes) -> str | None:
    # legacy_version(2) random(32) session_id(1+n) cipher(2) compression(1)
    if len(hello) < 35 or hello[2:34] == HELLO_RETRY:
        return None
    pos = 35 + hello[34] + 3
    end = pos + 2 + int.from_bytes(hello[pos : pos + 2], "big")
    pos += 2
    while pos + 4 <= min(end, len(hello)):
        ext = int.from_bytes(hello[pos : pos + 2], "big")
        size = int.from_bytes(hello[pos + 2 : pos + 4], "big")
        if ext == KEY_SHARE and size >= 2:
            gid = int.from_bytes(hello[pos + 4 : pos + 6], "big")
            return GROUPS.get(gid, f"0x{gid:04x}")
        pos += 4 + size
    return None


# ------------------------------------------------------------------ server


def serve(cert: str, key: str, port_file: str) -> int:
    """Echo one line per connection over TLS 1.3 until killed."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(cert, key)
    with socket.create_server(("127.0.0.1", 0)) as sock:
        with open(port_file + ".tmp", "w", encoding="utf-8") as fh:
            fh.write(str(sock.getsockname()[1]))
        os.replace(port_file + ".tmp", port_file)
        while True:
            conn, _ = sock.accept()
            try:
                with ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.sendall(tls.recv(64))
            except (OSError, ssl.SSLError):
                continue


# ------------------------------------------------------------------- relay


def _pipe(src: socket.socket, dst: socket.socket, seen: bytearray | None) -> None:
    try:
        while True:
            chunk = src.recv(65536)
            if not chunk:
                break
            if seen is not None and len(seen) < 65536:
                seen.extend(chunk)
            dst.sendall(chunk)
    except OSError:
        # The other side closed or reset: this direction is done, and the
        # finally below shuts both sockets so the other direction ends too.
        pass
    finally:
        for s in (src, dst):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                # Already shut down or reset by the peer: nothing left to close.
                pass


def relay(upstream_port: int, seen: bytearray) -> tuple[int, threading.Thread]:
    """Listen once on a free port; forward to upstream_port, recording what
    the server sends into seen.  Returns the port and the relay's thread,
    which ends (every socket closed) once both directions have."""
    listener = socket.create_server(("127.0.0.1", 0))

    def run() -> None:
        with listener:
            client, _ = listener.accept()
        with client, socket.create_connection(("127.0.0.1", upstream_port)) as server:
            upward = threading.Thread(
                target=_pipe, args=(client, server, None), daemon=True
            )
            upward.start()
            _pipe(server, client, seen)
            upward.join(20)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return listener.getsockname()[1], thread


# ------------------------------------------------------------------ client


def _wait_port(path: str, proc: subprocess.Popen, seconds: float = 20) -> int:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                return int(fh.read())
        if proc.poll() is not None:
            raise RuntimeError(f"the server exited with {proc.returncode}")
        time.sleep(0.1)
    raise RuntimeError("the server did not start")


def probe(server_python: str, cert: str, key: str) -> dict:
    """The group this Python negotiates with a server run by server_python."""
    with tempfile.TemporaryDirectory() as work:
        port_file = os.path.join(work, "port")
        args = [server_python, "-I", os.path.abspath(__file__), "serve"]
        args += ["--cert", cert, "--key", key, "--port-file", port_file]
        with subprocess.Popen(args) as server:  # nosec B603 -- our own script, no shell
            try:
                seen = bytearray()
                port, relaying = relay(_wait_port(port_file, server), seen)
                ctx = ssl.create_default_context(cafile=cert)
                # The server accepts only TLS 1.3 (serve above) and the group
                # is read off a TLS 1.3 ServerHello: never offer anything older.
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
                with socket.create_connection(("127.0.0.1", port), timeout=20) as raw:
                    with ctx.wrap_socket(raw, server_hostname="localhost") as tls:
                        tls.sendall(b"ping\n")
                        tls.recv(64)
                        version = tls.version()
                relaying.join(20)
            finally:
                server.kill()
    return {
        "group": server_hello_group(bytes(seen)),
        "tls": version,
        "python": platform.python_version(),
        "openssl": ssl.OPENSSL_VERSION,
        "machine": platform.machine(),
        "executable": sys.executable,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd")
    srv = sub.add_parser("serve")
    for p in (parser, srv):
        p.add_argument("--cert", required=p is srv)
        p.add_argument("--key", required=p is srv)
    srv.add_argument("--port-file", required=True)
    parser.add_argument("--server-python")
    parser.add_argument("--expect")
    args = parser.parse_args(argv)
    if args.cmd == "serve":
        return serve(args.cert, args.key, args.port_file)
    if not (args.server_python and args.cert and args.key):
        parser.error("--server-python, --cert and --key are required")
    result = probe(args.server_python, args.cert, args.key)
    print(json.dumps(result, sort_keys=True))
    if args.expect and result["group"] != args.expect:
        print(
            f"expected {args.expect}, negotiated {result['group']} "
            f"({result['openssl']}, {result['executable']})",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
