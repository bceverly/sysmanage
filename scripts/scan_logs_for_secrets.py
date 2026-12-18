#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Scan captured logs for secrets (ROADMAP 28.5).

Run after a test run over the logs it captured (``make scan-test-logs`` runs
both test trees with every log record written to ``build/test-logs/`` and
then this).  Two kinds of finding:

1. A SEEDED secret: a fake secret the test fixtures use (the test JWT secret,
   the fixtures' passwords, the canary values in
   tests/test_log_secret_canary.py).  Each must be absent from every log; one
   found means some code path logged a secret it was handed.
2. A secret-SHAPED string: a private key block, a signed token (JWT), a
   bearer credential, a SysManage API key, an OpenBAO token, an AWS access
   key, a password hash, or a ``password=...`` style pair whose value is not
   redacted.  The shapes follow the agent's redaction rules
   (sysmanage-agent src/sysmanage_agent/utils/log_redaction.py).

Findings print as ``file:line: kind: excerpt`` with the secret itself masked,
so the report is safe to paste.  Exit status 1 when anything is found.

Never calls git.  Usage::

    python3 scripts/scan_logs_for_secrets.py build/test-logs
    python3 scripts/scan_logs_for_secrets.py --seed 'another-value' some.log
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Iterable, Iterator, List, NamedTuple, Sequence

# Fake secrets the fixtures hand to the code under test.  Distinctive values
# only: a short, common one ("testpass") would match ordinary words.
SEEDS = (
    "test_jwt_secret_key_for_testing_purposes_32bytes",  # tests/conftest.py
    "TestPassword123!",  # tests/api/conftest.py
    # tests/test_log_secret_canary.py hands these to the real code paths
    "canary-password-Q7v9w2x",
    "Ccanary9k2m4n6p8q0r2s4t6u8",
)

REDACTED_VALUES = re.compile(
    r"""^(?:\[?redacted\]?|\*+|<redacted>|none|null|true|false|set|unset|"""
    r"""configured|present|missing|hidden|masked|\[hidden\]|\.\.\.|-+|0|""|'')\Z""",
    re.IGNORECASE,
)

SHAPES = (
    (
        "private key",
        re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----\s*[A-Za-z0-9+/=]{16}"),
    ),
    (
        "signed token (JWT)",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,}"),
    ),
    ("bearer credential", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    ("SysManage API key", re.compile(r"\bsmk_[A-Za-z0-9_-]{20,}")),
    ("OpenBAO token", re.compile(r"\b(?:hvs|hvb|hvr|s)\.[A-Za-z0-9_-]{24,}")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("password hash", re.compile(r"\$argon2(?:id|i|d)\$v=\d+\$[^\s\"']{20,}")),
)

# key=value / key: value / "key": "value" with a secret-named key
_PAIR = re.compile(
    r"""(?P<key>["']?(?:[A-Za-z_]*_)?(?:password|passwd|passphrase|secret|"""
    r"""api_key|apikey|access_key|private_key|client_secret|token)["']?)"""
    r"""\s*[:=]\s*(?P<value>"[^"\n]*"|'[^'\n]*'|[^\s,;&)}\]]+)""",
    re.IGNORECASE,
)
# Fake secrets tests put into EXCEPTION TEXT on purpose, to prove the text
# never reaches a client or a stored field
# (tests/test_no_exception_text_in_responses.py and
# tests/test_no_exception_text_in_stored_fields.py).  The server logging an
# exception's text is expected; these lines are not findings.
INJECTED = ("password=hunter2 at db.internal:5432",)

# Values that are a description of the secret, not the secret.
_PAIR_SAFE_VALUE = re.compile(
    r"""^(?:<.*|MagicMock.*|Mock.*|\{.*|\[.*|\(.*|%[sdr]|\{\}|"""
    r"""\d{1,4}|[a-z_]+\(.*|ANY|True|False|None|str|bytes|Optional.*|"""
    # source code in a traceback: an attribute path, not a value
    r"""[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+,?)\Z"""
)
# Key names that look secret but are not (lengths, flags, names of fields).
_PAIR_SAFE_KEY = re.compile(
    r"""(?:_set|_hint|_ref|_id|_path|_name|_type|_len|_length|_count|"""
    r"""_at|_hash|_present|_configured|_file|_url|_expires|_status)["']?$""",
    re.IGNORECASE,
)


class Finding(NamedTuple):
    path: str
    line: int
    kind: str
    excerpt: str


def mask(secret: str) -> str:
    """The first few characters and the length; never the whole value."""
    head = secret[:4] if len(secret) > 8 else ""
    return f"{head}...({len(secret)} chars)"


def _pair_findings(text: str) -> Iterator[tuple]:
    for match in _PAIR.finditer(text):
        key = match.group("key")
        value = match.group("value").strip("\"'")
        if _PAIR_SAFE_KEY.search(key) or len(value) < 6:
            continue
        if REDACTED_VALUES.match(value) or _PAIR_SAFE_VALUE.match(value):
            continue
        yield "secret-named pair", f"{key.strip(chr(34) + chr(39))}={mask(value)}"


def scan_line(line: str, seeds: Sequence[str]) -> Iterator[tuple]:
    """(kind, masked excerpt) for each secret in one line."""
    for seed in seeds:
        if seed and seed in line:
            yield "seeded test secret", mask(seed)
    for kind, pattern in SHAPES:
        for match in pattern.finditer(line):
            yield kind, mask(match.group(0))
    if not any(injected in line for injected in INJECTED):
        yield from _pair_findings(line)


def iter_files(paths: Iterable[str]) -> Iterator[Path]:
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for root, _dirs, files in os.walk(path):
                for name in sorted(files):
                    yield Path(root) / name
        elif path.is_file():
            yield path


def scan(paths: Iterable[str], seeds: Sequence[str]) -> List[Finding]:
    findings: List[Finding] = []
    for path in iter_files(paths):
        with open(path, encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                for kind, excerpt in scan_line(line, seeds):
                    findings.append(Finding(str(path), number, kind, excerpt))
    return findings


def _summary(findings: List[Finding], limit: int) -> None:
    for finding in findings[:limit]:
        print(f"{finding.path}:{finding.line}: {finding.kind}: {finding.excerpt}")
    if len(findings) > limit:
        print(f"... and {len(findings) - limit} more")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("paths", nargs="+", help="log files or directories")
    parser.add_argument(
        "--seed", action="append", default=[], help="another value that must be absent"
    )
    parser.add_argument("--limit", type=int, default=200, help="findings to print")
    args = parser.parse_args(argv)

    files = list(iter_files(args.paths))
    if not files:
        print(
            "No log files to scan.\n"
            "  1. Run `make scan-test-logs` to run the tests with their logs captured,\n"
            "  2. or pass the directory or files that hold the logs.",
            file=sys.stderr,
        )
        return 2
    findings = scan([str(f) for f in files], list(SEEDS) + args.seed)
    if not findings:
        print(f"[OK] no secrets in {len(files)} log file(s)")
        return 0
    print(f"[FAIL] {len(findings)} secret(s) in the logs:")
    _summary(findings, args.limit)
    print(
        "\nWhat to do:\n"
        "  1. Open each line above and find the log call that wrote it.\n"
        "  2. Log the secret's name or a fact about it (set / not set), never its value.\n"
        "  3. Run `make scan-test-logs` again."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
