# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The SHA-256 of a package an agent is about to install as root, read from
the package's publisher by the server itself (ROADMAP 28.3, Bryan's decision
2026-12-18).

An agent that reaches root through sudo / doas no longer installs a package
FILE with the package tool: code running as its account could have put a
package of its own making where the file was.  The root helper installs it
(op ``package_install``) only with a ``package_hashes`` command this server
signed for the host, holding the file's SHA-256.  This module finds that
hash -- never from the agent, always from the publisher, for the NEWEST
release only (so an old, vulnerable package is never vouched for):

* ``restate`` (Equip): the latest restate GitHub release's ``SHA256SUMS``;
* ``agent`` (self-upgrade): the agent repository's ``latest.txt`` for the
  channel, then ``packages/<version>/<asset>.sha512`` and ``.sha256``
  (SHA-512 since 28.28; a release without one of them is still vouched for
  with the other, and the helper checks every digest the command carries);
* an air-gapped server (the ``repository`` role) reaches neither: it vouches
  for what its own tools repository kept after checking an imported bundle
  against the bundle's signed manifest.

Answers are cached for a few minutes: one Equip of a fleet asks once.
"""

from __future__ import annotations

import posixpath
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from urllib.parse import urljoin, urlsplit

import httpx

RESTATE_RELEASES = "https://github.com/bceverly/restate/releases"
AGENT_REPOSITORY = "https://repo.sysmanage.org/agent"
KIND_RESTATE = "restate"
KIND_AGENT = "agent"
MAX_NAMES = 4
COMMAND_TYPE = "package_hashes"
CACHE_SECONDS = 300
SUMS_LIMIT = 1 << 20
SMALL_LIMIT = 4096
MAX_REDIRECTS = 5
# The only hosts a fetch (or a redirect) may reach: restate's releases on
# GitHub, the asset host GitHub hands release downloads to, and the agent
# repository.
PUBLISHER_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "repo.sysmanage.org",
    }
)

# These check untrusted names: [0-9], never \d, which in a str pattern also
# matches other scripts' digits (Arabic-Indic, fullwidth, ...).
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HEX128 = re.compile(r"[0-9a-f]{128}\Z")
# The checksum files the agent repository publishes beside a package.
_AGENT_DIGESTS = (("sha512", _HEX128), ("sha256", _HEX64))
_VERSION = re.compile(
    r"[0-9][0-9A-Za-z.+~_-]{0,63}\Z"  # NOSONAR - ASCII digits on purpose (\d is Unicode)
)
_TAG = re.compile(
    r"v?[0-9][0-9A-Za-z.+~_-]{0,63}\Z"  # NOSONAR - ASCII digits on purpose (\d is Unicode)
)
# A restate release file: what the helper accepts as a name (no path).
_RESTATE_NAME = re.compile(r"restate[A-Za-z0-9._+~-]{1,200}\Z")
# An agent asset under its channel: an optional release and processor folder
# (OpenBSD's ``8.0/arm64/``), then the file.
_AGENT_ASSET = re.compile(
    r"(?:[0-9]{1,2}\.[0-9]{1,2}/)?"  # NOSONAR - ASCII digits on purpose (\d is Unicode)
    r"(?:[a-z0-9_]{1,16}/)?sysmanage-agent-[A-Za-z0-9._+~-]{1,150}\Z"
)

# Every part of an agent repository URL is one of the server's own values:
# the channel and each word of an asset name are looked up in these tables
# (which hold the published layout), the version is the repository's own
# latest.txt.  Nothing a host sends is put into a URL.
AGENT_CHANNELS = ("alpine", "freebsd", "mac", "netbsd", "openbsd", "windows")
_AGENT_PREFIX = "sysmanage-agent-"
_EXTENSIONS = (".apk", ".exe", ".msi", ".pkg", ".tgz")
_ARCHES = (
    "aarch64", "amd64", "arm64", "armhf", "armv7", "loongarch64", "powerpc64",
    "powerpc64le", "ppc64le", "riscv64", "s390x", "x64", "x86", "x86_64",
)  # fmt: skip


def _table(values) -> Dict[str, str]:
    return {value: value for value in values}


_CHANNEL_TABLE = _table(AGENT_CHANNELS)
_EXTENSION_TABLE = _table(_EXTENSIONS)
_ARCH_TABLE = _table(_ARCHES)
# OpenBSD's release folder (8.0/).
_RELEASE_TABLE = _table(f"{a}.{b}" for a in range(100) for b in range(100))
# OpenBSD's package revision after the version (...3.15.0.40p0.tgz).
_REVISION_TABLE = _table(f"p{n}" for n in range(100))
# The words after the version: system + release (freebsd14, alpine320) or
# processor.
_WORD_TABLE = _table(
    ["windows", "macos", *_ARCHES]
    + [f"{system}{n}" for system in ("alpine", "freebsd", "netbsd", "openbsd")
       for n in range(1000)]
)  # fmt: skip

_cache: Dict[str, Tuple[float, Any]] = {}
_cache_lock = threading.Lock()


class VouchRefused(Exception):
    """No hash for this request; ``status`` is the HTTP answer, ``code`` a
    short machine-readable reason the agent shows its operator."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


def _allowed_hop(url: str) -> str:
    """``url`` when it is https on a publisher host, else ``ValueError``."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in PUBLISHER_HOSTS:
        raise ValueError(f"not an https publisher URL: {url}")
    return url


def _get(url: str, limit: int) -> Tuple[str, bytes]:
    """``(final URL, body)`` of an https GET, at most ``limit`` bytes.

    Redirects are followed by hand, and only to https on a publisher host
    (GitHub hands a release download to its asset host): never to a host
    someone else names."""
    url = _allowed_hop(url)
    for _hop in range(MAX_REDIRECTS + 1):
        with httpx.stream(
            "GET", url, headers={"User-Agent": "sysmanage-server"}, timeout=30,
            follow_redirects=False,
        ) as response:  # fmt: skip
            if response.is_redirect:
                url = _allowed_hop(urljoin(url, response.headers["location"]))
                continue
            response.raise_for_status()
            return url, _read_capped(response, url, limit)
    raise ValueError(f"{url}: too many redirects")


def _read_capped(response: httpx.Response, url: str, limit: int) -> bytes:
    data = bytearray()
    for chunk in response.iter_bytes():
        data += chunk
        if len(data) > limit:
            raise ValueError(f"{url}: larger than {limit} bytes")
    return bytes(data)


def _cached(key: str, load: Callable[[], Any]) -> Any:
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1]
    value = load()
    with _cache_lock:
        _cache[key] = (now, value)
    return value


def parse_sums(text: str) -> Dict[str, str]:
    """``{file name: sha256}`` of a ``sha256sum`` listing (``./`` and the
    binary marker ``*`` dropped); lines that are not one are skipped."""
    found = {}
    for line in text.splitlines():
        words = line.split()
        if len(words) != 2 or not _HEX64.fullmatch(words[0].lower()):
            continue
        name = words[1].lstrip("*")
        name = name[2:] if name.startswith("./") else name
        if "/" not in name:
            found[name] = words[0].lower()
    return found


def restate_latest(get=_get) -> Tuple[str, Dict[str, str]]:
    """``(version, {file name: sha256})`` of restate's latest release."""

    def load():
        final, _body = get(f"{RESTATE_RELEASES}/latest", SMALL_LIMIT * 256)
        tag = final.rstrip("/").rsplit("/", 1)[-1]
        if "/releases/tag/" not in final or not _TAG.fullmatch(tag):
            raise ValueError(f"no release tag in {final}")
        _url, sums = get(f"{RESTATE_RELEASES}/download/{tag}/SHA256SUMS", SUMS_LIMIT)
        return tag.lstrip("v"), parse_sums(sums.decode("utf-8", "replace"))

    return _cached("restate", load)


def _looked_up(table: Dict[str, str], value: str) -> str:
    """The table's own copy of ``value``; ``VouchRefused`` when absent."""
    found = table.get(value)
    if found is None:
        raise VouchRefused(422, "bad_names")
    return found


def _asset_folder(folders: List[str]) -> str:
    """``8.0/`` or ``8.0/arm64/`` (OpenBSD), each part from a table."""
    if not folders:
        return ""
    parts = [_looked_up(_RELEASE_TABLE, folders[0])]
    parts += [_looked_up(_ARCH_TABLE, folder) for folder in folders[1:]]
    return "/".join(parts) + "/"


def _asset_tail(tail: str) -> str:
    """What follows the version (``p0.tgz``, ``-freebsd14-aarch64.pkg``),
    rebuilt from the tables."""
    extension = next((e for e in _EXTENSIONS if tail.endswith(e)), None)
    if extension is None:
        raise VouchRefused(422, "bad_names")
    revision, *words = tail[: -len(extension)].split("-")
    rebuilt = _looked_up(_REVISION_TABLE, revision) if revision else ""
    for word in words:
        rebuilt += "-" + _looked_up(_WORD_TABLE, word)
    return rebuilt + _looked_up(_EXTENSION_TABLE, extension)


def agent_asset(asset: str, current: str) -> str:
    """``asset`` rebuilt from the server's own values: its folders and words
    from the tables, its version ``current`` (the repository's latest.txt).
    An asset of another version is not in the latest release."""
    *folders, name = asset.split("/")
    if len(folders) > 2:
        raise VouchRefused(422, "bad_names")
    prefix = _AGENT_PREFIX + current
    if not name.startswith(prefix):
        raise VouchRefused(404, "not_in_latest_release")
    return _asset_folder(folders) + prefix + _asset_tail(name[len(prefix) :])


def _not_found(error: Exception) -> bool:
    response = getattr(error, "response", None)
    return getattr(response, "status_code", None) == 404


def _agent_digests(url: str, asset: str, get) -> Dict[str, str]:
    """``{algorithm: hex}`` of each checksum file published beside ``url``:
    one that is not there (404, an older release) is skipped, one that is
    there must be a digest, and at least one must be there."""
    found = {}
    for algorithm, shape in _AGENT_DIGESTS:
        try:
            body = get(f"{url}.{algorithm}", SMALL_LIMIT)[1]
        except httpx.HTTPStatusError as error:
            if _not_found(error):
                continue
            raise
        words = body.decode("ascii", "replace").split()
        if not words or not shape.fullmatch(words[0].lower()):
            raise ValueError(f"no {algorithm} checksum for {asset}")
        found[algorithm] = words[0].lower()
    if not found:
        raise ValueError(f"no checksum for {asset}")
    return found


def agent_latest(
    channel: str, assets: Sequence[str], get=_get
) -> Tuple[str, Dict[str, Dict[str, str]]]:
    """``(version, {file name: {algorithm: hex}})`` of the agent channel's
    latest release, for ``assets`` (keyed by the file's own name)."""
    channel = _looked_up(_CHANNEL_TABLE, channel)

    def version():
        _url, text = get(f"{AGENT_REPOSITORY}/{channel}/latest.txt", 64)
        value = text.decode("ascii", "replace").strip()
        if not _VERSION.fullmatch(value):
            raise ValueError("unreadable latest.txt")
        return value

    current = _cached(f"agent:{channel}", version)
    sums = {}
    for asset in [agent_asset(asset, current) for asset in assets]:

        def digest(asset=asset):
            url = f"{AGENT_REPOSITORY}/{channel}/packages/{current}/{asset}"
            return _agent_digests(url, asset, get)

        sums[posixpath.basename(asset)] = _cached(
            f"agent:{channel}:{current}:{asset}", digest
        )
    return current, sums


def _checked(kind: str, names: Sequence[str], channel: Optional[str]) -> List[str]:
    if not names or len(names) > MAX_NAMES or len(set(names)) != len(names):
        raise VouchRefused(422, "bad_names")
    if kind == KIND_RESTATE:
        if channel is not None or not all(_RESTATE_NAME.fullmatch(n) for n in names):
            raise VouchRefused(422, "bad_names")
    elif kind == KIND_AGENT:
        if channel not in _CHANNEL_TABLE:
            raise VouchRefused(422, "bad_channel")
        if not all(_AGENT_ASSET.fullmatch(n) and ".." not in n for n in names):
            raise VouchRefused(422, "bad_names")
    else:
        raise VouchRefused(422, "bad_kind")
    return list(names)


def vouched(kind: str, names: Sequence[str], channel: Optional[str] = None,
            get=None) -> Tuple[str, Dict[str, Dict[str, str]]]:  # fmt: skip
    """``(version, {file name: {algorithm: hex}})`` for these published
    files of the newest release; ``VouchRefused`` when the publisher does
    not list one.  restate and the air-gapped repository list SHA-256; the
    agent repository SHA-512 and SHA-256."""
    names = _checked(kind, names, channel)
    if _air_gapped():
        version, listed = airgap_hashes(names)
        return version, {name: {"sha256": sha} for name, sha in listed.items()}
    get = get or _get
    try:
        if kind == KIND_RESTATE:
            version, listed = restate_latest(get)
            sums = {n: {"sha256": listed[n]} for n in names if n in listed}
        else:
            version, sums = agent_latest(str(channel), names, get)
    except (httpx.HTTPError, ValueError, OSError) as error:
        if _not_found(error):
            raise VouchRefused(404, "not_published") from error
        raise VouchRefused(502, "publisher_unreachable") from error
    if len(sums) != len(names):
        raise VouchRefused(404, "not_in_latest_release")
    return version, sums


def hashes(kind: str, names: Sequence[str], channel: Optional[str] = None,
           get=None) -> Tuple[str, Dict[str, str]]:  # fmt: skip
    """``(version, {file name: sha256})``: ``vouched`` as SHA-256 alone
    (refused for a file the publisher lists no SHA-256 of)."""
    version, digests = vouched(kind, names, channel, get)
    sums = {name: d["sha256"] for name, d in digests.items() if "sha256" in d}
    if len(sums) != len(digests):
        raise VouchRefused(404, "not_published")
    return version, sums


def _air_gapped() -> bool:
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config  # noqa: PLC0415

    return config.is_repository()


def airgap_hashes(
    names: Sequence[str], repo_root: Optional[str] = None
) -> Tuple[str, Dict[str, str]]:
    """An air-gapped server reaches no publisher: the SHA-256 comes from its
    own tools repository, which kept only files matching an imported bundle's
    signed manifest (airgap_tools.verified_sums; Bryan, 2026-12-18).  The
    repository holds the last import's files only, so no older one."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import airgap_paths, airgap_tools  # noqa: PLC0415

    listed = airgap_tools.verified_sums(repo_root or airgap_paths.repo_root())
    sums = {}
    for name in names:
        base = posixpath.basename(name)
        if _HEX64.fullmatch(listed.get(base, "")):
            sums[base] = listed[base]
    if len(sums) != len(names):
        raise VouchRefused(404, "not_in_airgap_repository")
    return "airgap", sums


def envelope(kind: str, version: str, sums: Dict[str, Any]) -> Dict[str, Any]:
    """The command the helper checks (signed by the caller).  ``sums`` is
    ``hashes``' ``{name: sha256}`` or ``vouched``'s ``{name: {algorithm:
    hex}}``; each algorithm goes in its own ``package_<algorithm>`` (the
    helper checks every one there is for a file)."""
    parameters: Dict[str, Any] = {"kind": kind, "version": version}
    for name, digest in sums.items():
        digests = digest if isinstance(digest, dict) else {"sha256": digest}
        for algorithm, value in digests.items():
            parameters.setdefault(f"package_{algorithm}", {})[name] = value
    return {
        "message_type": "command",
        "message_id": str(uuid.uuid4()),
        "data": {
            "command_type": COMMAND_TYPE,
            "parameters": parameters,
        },
    }


def clear_cache() -> None:
    """Forget every answer (tests)."""
    with _cache_lock:
        _cache.clear()
