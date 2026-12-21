# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Keep secrets out of the server's logs, whoever writes the line (ROADMAP 28.5).

The server's own code logs names and fingerprints, never values (the
``sysmanage-secret-in-log`` Semgrep rule and scripts/scan_logs_for_secrets.py
keep it that way).  This is the net under that: every log record, from our
code or a library, is passed through ``redact_text`` when it is made, before
any handler (console, file, journald, syslog, remote syslog) sees it, and a
logged traceback is redacted the same way.  It cuts out:

* PEM blocks (private keys, certificates in a dump);
* ``Bearer`` / ``Basic`` credentials;
* JSON Web Tokens and OpenBAO tokens (``hvs.`` / ``hvb.`` / ``s.`` forms);
* the password in a URL or connection string (``scheme://user:PASSWORD@``);
* the value of any ``key: value`` / ``key=value`` pair whose key names a
  secret (password, secret, token, credential, private key, API key, access
  key, authorization, cookie).

The pair matcher is the agent's (sysmanage-agent utils/log_redaction.py,
ROADMAP 28.2): linear-time, so a hostile 20 KB value cannot stall a log call.
"""

import logging
import re
from typing import Any, List, Optional

REDACTED = "[REDACTED]"

_PEM_END = r"-----END [A-Z0-9 ]+-----"
_PEM = re.compile(
    rf"-----BEGIN [A-Z0-9 ]+-----(?:(?!{_PEM_END}).)*(?:{_PEM_END})?", re.DOTALL
)
_BEARER = re.compile(r"\b(bearer|basic)\s+[A-Z0-9._~+/=-]+", re.IGNORECASE)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+")
_BAO_TOKEN = re.compile(r"\b(?:hv[sbr]|s)\.[A-Za-z0-9_-]{20,}")
# scheme://user:password@host -- the user is kept, the password is not.
_URL_PASSWORD = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s:/@]+:)[^\s@/]+(@)", re.I)
_PAIR_KEY = re.compile(
    r"""(?P<key>(?:["']|(?<![\w.-]))[\w.-]++(?:\\?["'])?)(?P<sep>\s*+[:=]\s*+)""",
    re.IGNORECASE,
)
_SECRET_WORD = re.compile(
    r"""pass(?:word|wd|phrase)|secret|token|credential|private[_-]?key"""
    r"""|api[_-]?key|access[_-]?key|authorization|cookie|license[_-]?key"""
    r"""|registration[_-]?key|unseal""",
    re.IGNORECASE,
)
# Keys that name a secret but hold no value worth hiding: a fingerprint, a
# count, a flag, an id.
_HARMLESS_SUFFIX = re.compile(
    r"(?:_sha256|_hash|_hint|_id|_ref|_count|_set|_present|_presented|_expires_at"
    r"|_fingerprint|_prefix|_type|_name|_set_at)$",
    re.IGNORECASE,
)
_PAIR_VALUE = re.compile(
    r"""\\"(?:[^"\\\n]|\\[^"\n])*(?:\\")?"""
    r"""|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?"""
    r"""|\{[^{}\n]*\}?|\[[^\[\]\n]*\]?|[^\s,;&}\]]+""",
    re.IGNORECASE,
)


def _secret_key(key: str) -> bool:
    bare = key.strip("\"'\\")
    return bool(_SECRET_WORD.search(bare)) and not _HARMLESS_SUFFIX.search(bare)


def _redact_pairs(text: str) -> str:
    """Every secret-named pair's value replaced; the key and separator kept."""
    out: List[str] = []
    done = 0
    found = _PAIR_KEY.search(text)
    while found:
        key = found.group("key")
        value = _PAIR_VALUE.match(text, found.end()) if _secret_key(key) else None
        if value:
            quote = value.group()[0] if value.group()[:1] in ("'", '"') else ""
            out.append(text[done : found.start()])
            out.append(f"{key}{found.group('sep')}{quote}{REDACTED}{quote}")
            done = value.end()
            found = _PAIR_KEY.search(text, done)
        else:
            found = _PAIR_KEY.search(text, found.start() + 1)
    out.append(text[done:])
    return "".join(out)


def redact_text(text: Any) -> Any:
    """``text`` with secrets cut out; non-strings are returned unchanged."""
    if not isinstance(text, str) or not text:
        return text
    text = _PEM.sub("[REDACTED PEM BLOCK]", text)
    text = _BEARER.sub(lambda match: f"{match.group(1)} {REDACTED}", text)
    text = _JWT.sub(REDACTED, text)
    text = _BAO_TOKEN.sub(REDACTED, text)
    text = _URL_PASSWORD.sub(lambda m: f"{m.group(1)}{REDACTED}{m.group(2)}", text)
    return _redact_pairs(text)


_TRACEBACK_FORMATTER = logging.Formatter()


def redact_record(record: logging.LogRecord) -> logging.LogRecord:
    """Redact ``record``'s message (and traceback) in place.  A record whose
    message cannot be formatted is left alone: the handler reports that."""
    try:
        message = record.getMessage()
    except Exception:  # pylint: disable=broad-exception-caught
        return record
    cleaned = redact_text(message)
    if cleaned != message:
        record.msg = cleaned
        record.args = None
    if record.exc_info and not record.exc_text:
        try:
            text = _TRACEBACK_FORMATTER.formatException(record.exc_info)
        except Exception:  # pylint: disable=broad-exception-caught
            return record
        record.exc_text = redact_text(text)
    return record


class RedactingFilter(logging.Filter):  # pylint: disable=too-few-public-methods
    """``redact_record`` as a handler filter (for a handler made elsewhere)."""

    def filter(self, record: logging.LogRecord) -> bool:
        redact_record(record)
        return True


_previous_factory: Optional[Any] = None


def install() -> None:
    """Redact every log record of this process when it is made (once)."""
    global _previous_factory  # pylint: disable=global-statement
    if _previous_factory is not None:
        return
    previous = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        return redact_record(previous(*args, **kwargs))

    _previous_factory = previous
    logging.setLogRecordFactory(factory)


def installed() -> bool:
    return _previous_factory is not None
