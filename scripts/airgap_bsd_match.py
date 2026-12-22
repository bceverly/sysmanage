# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pure logic for the air-gap ISO's BSD dependency closures (ROADMAP 28.35).

Reads the official package repositories' own metadata, the way the
operating system's tools do, so the closure is resolved in Python on a
Linux build host (no BSD machine needed):

* FreeBSD: packagesite.yaml (one JSON object per line), signed by the
  repository key whose fingerprint FreeBSD ships in
  /usr/share/keys/pkg/trusted; every package's checksum is in it.
* NetBSD: pkg_summary (DEPENDS patterns, pkg_install's matching rules)
  and the repository's SHA512 list.  NetBSD's binary packages are not
  signed upstream.
* OpenBSD: the signify-signed SHA256 list of packages/ and
  packages-stable/, and each package's +CONTENTS (@depend lines).

Used by scripts/airgap_bsd_deps.py; tested by tests/test_airgap_bsd_deps.py.
"""

import base64
import fnmatch
import hashlib
import json
import re

# ---------------------------------------------------------------------------
# Trust anchors
# ---------------------------------------------------------------------------

# sha256 of the FreeBSD package repository's public key (PEM), as FreeBSD
# ships it in /usr/share/keys/pkg/trusted/pkg.freebsd.org.2013102301.
FREEBSD_REPO_FINGERPRINTS = frozenset(
    {"b0170035af3acc5f3f3ae1859dc717101b4e6c1d0a794ad554928ca0cbb2f438"}
)

# OpenBSD's package signing keys (signify), per release, as each release
# ships them in /etc/signify/openbsd-NN-pkg.pub.
OPENBSD_PKG_KEYS = {
    "7.9": "RWSw1kDLJJy6OYgnayEMReLV57z2rzx5jYNCghO+2ARwqd6KuwGFWSn7",
    "8.0": "RWRspL7ERnSFIscdEvBwVySymWNopP+CEZHbaB3IMJIt0bUXGBuIfUqC",
}


class ResolveError(Exception):
    """Metadata that cannot be trusted or used."""


# ---------------------------------------------------------------------------
# Signatures
# ---------------------------------------------------------------------------


def freebsd_verify_catalog(yaml_bytes, sig_bytes, pub_pem):
    """Check packagesite.yaml the way pkg(8) does with signature_type
    fingerprints: the key must be a trusted one, and its RSA signature
    (PKCS#1 v1.5, SHA-256) covers the hex SHA-256 of the catalog."""
    # pylint: disable=import-outside-toplevel
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    if hashlib.sha256(pub_pem).hexdigest() not in FREEBSD_REPO_FINGERPRINTS:
        raise ResolveError("the FreeBSD repository key is not a trusted one")
    key = serialization.load_pem_public_key(pub_pem)
    digest = hashlib.sha256(yaml_bytes).hexdigest().encode()
    try:
        key.verify(sig_bytes, digest, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature as exc:
        raise ResolveError("packagesite.yaml does not match its signature") from exc


def signify_verify(signed_text, pubkey_b64):
    """Verify a signify -e (embedded) message; return the message.

    The first two lines are the untrusted comment and the signature
    (``Ed`` + 8-byte key number + 64-byte Ed25519 signature); the rest is
    the signed message.  The key is ``Ed`` + key number + 32-byte key."""
    # pylint: disable=import-outside-toplevel
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    lines = signed_text.split(b"\n", 2)
    if len(lines) < 3 or not lines[0].startswith(b"untrusted comment:"):
        raise ResolveError("not a signify-signed file")
    sig = base64.b64decode(lines[1])
    pub = base64.b64decode(pubkey_b64)
    if len(sig) != 74 or len(pub) != 42 or sig[:2] != b"Ed" or pub[:2] != b"Ed":
        raise ResolveError("malformed signify signature or key")
    if sig[2:10] != pub[2:10]:
        raise ResolveError("signed with another key than the release's")
    try:
        Ed25519PublicKey.from_public_bytes(pub[10:]).verify(sig[10:], lines[2])
    except InvalidSignature as exc:
        raise ResolveError("signify signature does not verify") from exc
    return lines[2]


# ---------------------------------------------------------------------------
# Checksums
# ---------------------------------------------------------------------------

_ZBASE32 = "ybndrfg8ejkmcpqxot1uwisza345h769"


def pkg_base32(data):
    """pkg(8)'s base32: z-base-32 alphabet, bits taken least significant
    first."""
    out, acc, bits = [], 0, 0
    for byte in data:
        acc |= byte << bits
        bits += 8
        while bits >= 5:
            out.append(_ZBASE32[acc & 0x1F])
            acc >>= 5
            bits -= 5
    if bits:
        out.append(_ZBASE32[acc & 0x1F])
    return "".join(out)


def freebsd_sum_matches(data, want):
    """Does a package file match the catalog's ``sum``?  pkg(8) writes
    ``1$<sha256 hex>`` or ``2$<blake2b base32>``; old catalogs a bare hex."""
    kind, sep, value = want.partition("$")
    if not sep:
        kind, value = "1", want
    if kind == "1":
        return hashlib.sha256(data).hexdigest() == value
    if kind == "2":
        return pkg_base32(hashlib.blake2b(data).digest()) == value
    if kind == "5":
        return pkg_base32(hashlib.blake2s(data).digest()) == value
    raise ResolveError(f"unknown pkg checksum type {kind}")


def parse_sha_list(text):
    """``SHA256 (name) = value`` / ``SHA512 (All/name) = value`` lines into
    {basename: value}."""
    sums = {}
    for line in text.splitlines():
        match = re.match(r"^SHA(?:256|512) \((?:All/)?([^)]+)\) = (\S+)\Z", line)
        if match:
            sums[match.group(1)] = match.group(2)
    return sums


def sha_matches(data, want):
    """Hex SHA-512 / SHA-256, or base64 SHA-256 (OpenBSD's lists)."""
    if len(want) == 128:
        return hashlib.sha512(data).hexdigest() == want
    if len(want) == 64:
        return hashlib.sha256(data).hexdigest() == want
    return base64.b64encode(hashlib.sha256(data).digest()).decode() == want


# ---------------------------------------------------------------------------
# FreeBSD
# ---------------------------------------------------------------------------


def parse_packagesite(text):
    """packagesite.yaml into {name: {version, deps, path, sum, size}}."""
    catalog = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        catalog[entry["name"]] = {
            "version": entry["version"],
            "deps": sorted((entry.get("deps") or {}).keys()),
            "path": entry.get("repopath") or entry["path"],
            "sum": entry["sum"],
            "size": entry.get("pkgsize"),
        }
    return catalog


def freebsd_manifest_deps(manifest_json):
    """Dependency names of a package's +MANIFEST."""
    return sorted((json.loads(manifest_json).get("deps") or {}).keys())


# ---------------------------------------------------------------------------
# NetBSD (pkg_install's dewey.c and pkg_match)
# ---------------------------------------------------------------------------

_DEWEY_WORDS = (("alpha", -3), ("beta", -2), ("pre", -1), ("rc", -1), ("pl", 0))


def _dewey_alpha(ver, i, parts):
    """One non-digit token of a dewey version; returns the new index."""
    low = ver[i:].lower()
    for word, value in _DEWEY_WORDS:
        if low.startswith(word):
            parts.append(value)
            return i + len(word)
    if ver[i] in "._":
        parts.append(0)
    elif ver[i].isalpha():
        parts.extend((0, ord(ver[i].lower()) - ord("a") + 1))
    return i + 1


def dewey_key(ver):
    """A NetBSD version as (components, nb revision)."""
    parts, i = [], 0
    nbrev = 0
    while i < len(ver):
        if ver[i].isdigit():
            j = i
            while j < len(ver) and ver[j].isdigit():
                j += 1
            parts.append(int(ver[i:j]))
            i = j
        elif ver[i:].lower().startswith("nb"):
            digits = re.match(r"\d*", ver[i + 2 :]).group(0)
            nbrev = int(digits or 0)
            break
        else:
            i = _dewey_alpha(ver, i, parts)
    return parts, nbrev


def dewey_cmp(left, right):
    """-1 / 0 / 1, as pkg_install compares two versions."""
    lparts, lnb = dewey_key(left)
    rparts, rnb = dewey_key(right)
    width = max(len(lparts), len(rparts))
    lparts += [0] * (width - len(lparts))
    rparts += [0] * (width - len(rparts))
    for a, b in zip(lparts, rparts):
        if a != b:
            return -1 if a < b else 1
    return (lnb > rnb) - (lnb < rnb)


def split_pkgname(name):
    """``nginx-1.30.9`` into (``nginx``, ``1.30.9``): the version follows
    the last hyphen."""
    stem, _, version = name.rpartition("-")
    return stem, version


_OPS = {
    ">=": lambda c: c >= 0,
    "<=": lambda c: c <= 0,
    ">": lambda c: c > 0,
    "<": lambda c: c < 0,
}


def _expand_braces(pattern):
    """csh-style {a,b} alternatives, as pkg_match expands them."""
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    out = []
    for alt in match.group(1).split(","):
        out += _expand_braces(pattern[: match.start()] + alt + pattern[match.end() :])
    return out


def _dewey_match(pattern, name):
    first = min(i for i in (pattern.find("<"), pattern.find(">")) if i >= 0)
    stem, version = split_pkgname(name)
    if stem != pattern[:first]:
        return False
    for op, ver in re.findall(r"(>=|<=|>|<)([^<>]+)", pattern[first:]):
        if not _OPS[op](dewey_cmp(version, ver)):
            return False
    return True


def netbsd_match(pattern, name):
    """Does package ``name`` satisfy a DEPENDS / @pkgdep pattern?"""
    for alt in _expand_braces(pattern):
        if "<" in alt or ">" in alt:
            if _dewey_match(alt, name):
                return True
        elif fnmatch.fnmatchcase(name, alt):
            return True
    return False


def parse_pkg_summary(text):
    """pkg_summary into {PKGNAME: {deps, file, size}}."""
    catalog = {}
    for block in text.split("\n\n"):
        fields = {"DEPENDS": []}
        for line in block.splitlines():
            key, sep, value = line.partition("=")
            if not sep:
                continue
            if key == "DEPENDS":
                fields["DEPENDS"].append(value)
            else:
                fields.setdefault(key, value)
        if "PKGNAME" in fields:
            catalog[fields["PKGNAME"]] = {
                "deps": fields["DEPENDS"],
                "file": fields.get("FILE_NAME", fields["PKGNAME"] + ".tgz"),
                "size": int(fields.get("FILE_SIZE", 0) or 0),
            }
    return catalog


def netbsd_best(pattern, names):
    """The newest package satisfying the pattern (pkg_add's best match)."""
    found = [n for n in names if netbsd_match(pattern, n)]
    if not found:
        return None
    best = found[0]
    for name in found[1:]:
        if dewey_cmp(split_pkgname(name)[1], split_pkgname(best)[1]) > 0:
            best = name
    return best


def plus_contents_deps(contents):
    """@pkgdep (NetBSD) or @depend (OpenBSD) patterns of a +CONTENTS."""
    deps = []
    for line in contents.splitlines():
        if line.startswith("@pkgdep "):
            deps.append(line.split(None, 1)[1].strip())
        elif line.startswith("@depend "):
            # pkgpath:pattern:default-name
            parts = line.split(None, 1)[1].strip().split(":")
            if len(parts) >= 3:
                deps.append(parts[1])
    return deps


# ---------------------------------------------------------------------------
# OpenBSD (packages-specs(7))
# ---------------------------------------------------------------------------


def openbsd_split(name):
    """``py3-foo-1.2p0-flavor`` into (stem, version, flavor): the version is
    the first hyphen-separated part, after the first, that starts with a
    digit."""
    parts = name.split("-")
    for i in range(1, len(parts)):
        if parts[i][:1].isdigit():
            return "-".join(parts[:i]), parts[i], "-".join(parts[i + 1 :])
    return name, "", ""


def _obsd_component(comp):
    match = re.match(r"^(\d*)(.*)\Z", comp)
    num = int(match.group(1)) if match.group(1) else -1
    suffix = match.group(2)
    # 1.0rc1 < 1.0 < 1.0a
    rank = -1 if re.match(r"^(alpha|beta|pre|rc)", suffix) else (1 if suffix else 0)
    return (num, rank, suffix)


def openbsd_version_key(version):
    """A sortable key: (vN epoch, dotted parts, pN patch level)."""
    match = re.match(r"^(.*?)(?:p(\d+))?(?:v(\d+))?\Z", version)
    main, patch, epoch = match.group(1), match.group(2), match.group(3)
    return (
        int(epoch or 0),
        [_obsd_component(c) for c in main.split(".")],
        int(patch or -1),
    )


def openbsd_cmp(left, right):
    """-1 / 0 / 1 for two OpenBSD versions."""
    lkey, rkey = openbsd_version_key(left), openbsd_version_key(right)
    return (lkey > rkey) - (lkey < rkey)


def _obsd_spec_cmp(version, spec_ver):
    """Compare a package version with a spec's: like pkg_add, a spec that
    names no pN patch level ignores the package's (``=2.41.5`` matches
    2.41.5p1)."""
    lkey, rkey = openbsd_version_key(version), openbsd_version_key(spec_ver)
    if not re.search(r"p\d+(?:v\d+)?\Z", spec_ver):
        lkey = (lkey[0], lkey[1], rkey[2])
    return (lkey > rkey) - (lkey < rkey)


def _obsd_version_ok(spec, version):
    if spec in ("*", ""):
        return True
    if not re.match(r"^[<>=]", spec):
        return fnmatch.fnmatchcase(version, spec)
    for clause in spec.split(","):
        match = re.match(r"^(>=|<=|>|<|=)?(.+)\Z", clause)
        op, ver = match.group(1) or "=", match.group(2)
        cmp = _obsd_spec_cmp(version, ver)
        if op == "=" and cmp != 0:
            return False
        if op != "=" and not _OPS[op](cmp):
            return False
    return True


def openbsd_match(pattern, name):
    """Does package ``name`` satisfy an @depend pattern such as
    ``py3-yaml-*`` or ``python->=3.13,<3.14``?"""
    if "|" in pattern:
        return any(openbsd_match(p, name) for p in pattern.split("|"))
    stem, version, flavor = openbsd_split(name)
    # Split at the first "-" that starts a version (a digit, "*" or a
    # comparison): "py3-yaml-*" -> ("py3-yaml", "*").
    cut = next(
        (i for i, char in enumerate(pattern[:-1])
         if char == "-" and pattern[i + 1] in "0123456789*<>="),
        None,
    )  # fmt: skip
    if cut is None:
        return fnmatch.fnmatchcase(name, pattern)
    pstem, rest = pattern[:cut], pattern[cut + 1 :]
    if not fnmatch.fnmatchcase(stem, pstem):
        return False
    vspec, _, fspec = rest.partition("-")
    if vspec == "*":
        # stem-* matches every version and flavor.
        return True
    if not _obsd_version_ok(vspec, version):
        return False
    return fspec in ("", "*") or fnmatch.fnmatchcase(flavor, fspec)


def openbsd_best(pattern, names):
    """The newest package satisfying the pattern, preferring no flavor."""
    found = [n for n in names if openbsd_match(pattern, n)]
    if not found:
        return None

    def key(name):
        _stem, version, flavor = openbsd_split(name)
        return (openbsd_version_key(version), flavor == "")

    return max(found, key=key)


# ---------------------------------------------------------------------------
# Closure
# ---------------------------------------------------------------------------


def _resolve(roots, lookup):
    """Walk the specs: {spec: package id or None}, {package id: [specs]},
    and the specs nothing satisfied."""
    resolved, deps_of, missing = {}, {}, []
    stack = list(roots)
    while stack:
        spec = stack.pop()
        if spec in resolved:
            continue
        found = lookup(spec)
        resolved[spec] = found[0] if found else None
        if found is None:
            missing.append(spec)
        elif found[0] not in deps_of:
            deps_of[found[0]] = list(found[1])
            stack.extend(found[1])
    return resolved, deps_of, missing


def closure(roots, lookup):
    """Resolve the dependency closure of ``roots`` (dependency specs).

    ``lookup(spec)`` returns (package id, [dependency specs]) or None when
    the repository has nothing for the spec.  Returns (order, missing):
    package ids with every package after its dependencies (a cycle is cut
    where it closes), and the specs nothing satisfied."""
    resolved, deps_of, missing = _resolve(roots, lookup)
    order, seen = [], set()

    def visit(pkg, trail):
        if pkg in seen or pkg in trail:
            return
        trail.add(pkg)
        for dep in deps_of.get(pkg, []):
            if resolved.get(dep):
                visit(resolved[dep], trail)
        trail.discard(pkg)
        seen.add(pkg)
        order.append(pkg)

    for spec in roots:
        if resolved.get(spec):
            visit(resolved[spec], set())
    return order, missing
