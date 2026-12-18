# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Server / agent parity checks of the OS freshness audit (ROADMAP 28.25).

"We want to be able to natively run the server and the agent everywhere we
support either" (Bryan, 2026-12-14).  So:

* every (operating system, release, processor) one product is built for must
  be built for the other too, unless build-targets.yaml lists the difference
  under ``differences:`` with its reason -> ERROR otherwise;
* a ``differences:`` entry that no longer matches anything -> WARNING (the
  list stays the truth, not a graveyard);
* a docs downloads.yaml row whose processors differ from what build-targets
  declares for that product and release -> ERROR.

The union of a product's channels is compared, so the server's Copr and the
agent's own RPM repository both count for "RHEL 9 on aarch64".  Targets with
no processors declared are compared by release only.
"""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from os_freshness_core import (
    ERROR,
    PRODUCT_NAMES,
    RERUN_STEP,
    TARGETS_FILE,
    WARNING,
    ConfigError,
    major_of,
    version_key,
)

PRODUCTS = ("server", "agent")
# One spelling per processor: Debian / BSD / Windows names -> the RPM ones.
# ppc64 is big-endian 64-bit POWER (OpenBSD's powerpc64), a different
# processor from little-endian ppc64le (FreeBSD's powerpc64le).
_ARCH_ALIASES = {
    "amd64": "x86_64",
    "x64": "x86_64",
    "arm64": "aarch64",
    "ppc64el": "ppc64le",
    "powerpc64le": "ppc64le",
    "powerpc64": "ppc64",
}
_KNOWN_ARCHS = {"x86_64", "aarch64", "ppc64le", "ppc64", "s390x", "riscv64"}
_WHOSE = (
    "Ours: one product is built where the other is not, and the difference is "
    "not listed with a reason (ROADMAP 28.25)."
)


def norm_arch(name) -> Optional[str]:
    """x86_64 / aarch64 / ppc64le / ppc64 / s390x / riscv64, or None if not a processor."""
    text = str(name).strip().lower()
    text = _ARCH_ALIASES.get(text, text)
    return text if text in _KNOWN_ARCHS else None


@dataclass
class Difference:
    """One ``differences:`` entry of build-targets.yaml."""

    index: int
    reason: str
    channels: Set[str] = field(default_factory=set)
    product: Optional[str] = None
    os: Optional[str] = None
    releases: Optional[Set[str]] = None
    processors: Optional[Set[str]] = None
    used: bool = False

    def label(self):
        """How the entry is named in a finding."""
        if self.channels:
            return f"differences[{self.index}] (channels {', '.join(sorted(self.channels))})"
        return f"differences[{self.index}] ({self.product} {self.os})"

    def matches(self, product, os_id, cycle, archs):
        """True when this entry covers ``product``'s extra (os, cycle, archs)."""
        if self.channels or self.product != product or self.os != os_id:
            return False
        if self.releases is not None and not (
            cycle in self.releases or major_of(cycle) in self.releases
        ):
            return False
        if self.processors is None or not archs:
            return True
        return set(archs) <= self.processors


def _string_set(value, what, index):
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(
            f"differences[{index}]: {what} must be a list of quoted strings"
        )
    return set(value)


def _parse_one_difference(index, entry, channel_ids, os_ids) -> Difference:
    """One ``differences:`` entry, checked; ConfigError when malformed."""
    if not isinstance(entry, dict) or not str(entry.get("reason") or "").strip():
        raise ConfigError(f"differences[{index}]: every entry needs a reason")
    diff = Difference(index, str(entry["reason"]).strip())
    diff.channels = _string_set(entry.get("channels"), "channels", index) or set()
    unknown = diff.channels - channel_ids
    if unknown:
        raise ConfigError(
            f"differences[{index}]: unknown channel(s) {', '.join(sorted(unknown))}"
        )
    if not diff.channels:
        _parse_release_scope(diff, index, entry, os_ids)
    return diff


def _parse_release_scope(diff, index, entry, os_ids):
    """Fill a channel-less difference's product / os / releases / processors."""
    diff.product, diff.os = entry.get("product"), entry.get("os")
    if diff.product not in PRODUCTS or diff.os not in os_ids:
        raise ConfigError(
            f"differences[{index}]: needs channels, or a product "
            f"(server / agent) and a known os"
        )
    diff.releases = _string_set(entry.get("releases"), "releases", index)
    procs = _string_set(entry.get("processors"), "processors", index)
    diff.processors = None if procs is None else {norm_arch(p) or p for p in procs}


def parse_differences(raw, channel_ids, os_ids) -> List[Difference]:
    """The ``differences:`` list, checked; ConfigError when malformed."""
    return [
        _parse_one_difference(index, entry, channel_ids, os_ids)
        for index, entry in enumerate(raw or [])
    ]


def _target_archs(chan, tgt):
    archs = tgt.archs or list(chan.get("processors") or [])
    return {a for a in (norm_arch(x) for x in archs) if a}


def product_platforms(config, excluded) -> Dict[str, Dict[Tuple[str, str], set]]:
    """product -> (os, cycle) -> processors (empty: not declared)."""
    out: Dict[str, Dict[Tuple[str, str], set]] = {p: {} for p in PRODUCTS}
    for chan in config.channels:
        if chan.id in excluded or chan.product not in out:
            continue
        for tgt in chan.targets:
            key = (tgt.os, tgt.cycle)
            out[chan.product].setdefault(key, set()).update(_target_archs(chan, tgt))
    return out


def _gaps(have, other):
    """(os, cycle, missing processors or None for the whole release)."""
    for key in sorted(have, key=lambda k: (k[0], version_key(k[1]))):
        mine = have[key]
        if key not in other:
            yield key[0], key[1], None, mine
            continue
        theirs = other[key]
        if mine and theirs and mine - theirs:
            yield key[0], key[1], mine - theirs, mine


def _release_text(config, os_id, cycle):
    name = (config.os.get(os_id) or {}).get("name", os_id)
    if cycle.startswith("codename:"):
        return f"{name} {cycle.split(':', 1)[1]}"
    return name if cycle == "rolling" else f"{name} {cycle}"


def _report_gap(config, report, product, os_id, cycle, missing, archs):
    other = "agent" if product == "server" else "server"
    what = _release_text(config, os_id, cycle)
    if missing is None:
        title = f"{what} has the {product} but not the {other}"
        detail = (
            f"{TARGETS_FILE} builds the {PRODUCT_NAMES[product]} for {what}"
            + (f" ({', '.join(sorted(archs))})" if archs else "")
            + f", and no channel builds the {PRODUCT_NAMES[other]} for it."
        )
    else:
        title = f"{what} on {', '.join(sorted(missing))} has the {product} but not the {other}"
        detail = (
            f"{TARGETS_FILE} builds the {PRODUCT_NAMES[product]} for {what} on "
            f"{', '.join(sorted(missing))}; the {PRODUCT_NAMES[other]} is built for "
            f"{what} but not on those processors."
        )
    report.add(
        ERROR,
        title,
        detail,
        _WHOSE,
        [
            f"Build the {other} there too: add the release / processor to one of its "
            f"channels in {TARGETS_FILE} and to the workflow or build service that channel names.",
            f"Or, if the difference is on purpose, list it in {TARGETS_FILE} -> differences "
            f"(product: {product}, os: {os_id}, releases, processors, reason).",
            RERUN_STEP,
        ],
    )


def check_parity(config, report):
    """Server and agent on the same (os, release, processor) triples."""
    diffs = parse_differences(
        config.differences, {c.id for c in config.channels}, set(config.os)
    )
    excluded = set()
    for diff in diffs:
        excluded |= diff.channels
        diff.used = bool(diff.channels)
    plats = product_platforms(config, excluded)
    if not all(plats.values()):
        # A declaration of one product only (a partial file) has nothing
        # to compare against.
        return
    for product in PRODUCTS:
        _check_product_gaps(config, report, product, plats, diffs)
    for diff in diffs:
        if not diff.used:
            _report_unused_difference(report, diff)


def _check_product_gaps(config, report, product, plats, diffs):
    """Report each gap of ``product`` that no listed difference explains."""
    other = "agent" if product == "server" else "server"
    for os_id, cycle, missing, archs in _gaps(plats[product], plats[other]):
        check = sorted(missing) if missing else sorted(archs)
        hit = next((d for d in diffs if d.matches(product, os_id, cycle, check)), None)
        if hit is not None:
            hit.used = True
            continue
        _report_gap(config, report, product, os_id, cycle, missing, archs)


def _report_unused_difference(report, diff):
    report.add(
        WARNING,
        f"Listed difference no longer occurs: {diff.label()}",
        f"{TARGETS_FILE} lists a server / agent difference ({diff.reason}) that "
        "no declared target produces any more.",
        "Ours: the list of reasons outlived the difference.",
        [f"Remove {diff.label()} from {TARGETS_FILE}.", RERUN_STEP],
    )


# --------------------------------------------------------------------- docs

_LABEL_ARCH = re.compile(r"^\s*([A-Za-z0-9_]+)(?:\s*\(.*\))?\s*\Z")


def row_processors(row) -> Set[str]:
    """Processors a downloads.yaml row shows (channels and plain file labels).

    sysmanage-nginx files and labels that are not a processor ("all
    processors", "Apple silicon and Intel") say nothing."""
    found = set()
    for chan in row.get("channels") or []:
        found |= _channel_processors(chan)
    for item in row.get("files") or []:
        match = _LABEL_ARCH.match(str(item.get("label") or ""))
        if match and norm_arch(match.group(1)):
            found.add(norm_arch(match.group(1)))
    return found


def _channel_processors(chan) -> Set[str]:
    """Processors one downloads.yaml channel names (arches, arch, chroots)."""
    found = set()
    for arch in list(chan.get("arches") or []) + [chan.get("arch")]:
        if arch and norm_arch(arch):
            found.add(norm_arch(arch))
    for chroot in chan.get("chroots") or []:
        arch = norm_arch(str(chroot).rsplit("-", 1)[-1])
        if arch:
            found.add(arch)
    return found


def _declared_archs(plats, product, os_id, value, compare):
    out, seen = set(), False
    for (pos, cycle), archs in plats.get(product, {}).items():
        if pos != os_id or cycle.startswith("codename:"):
            continue
        if (major_of(cycle) if compare == "major" else cycle) == value:
            seen = True
            out |= archs
    return out if seen else None


def check_docs_processors(config, downloads, split_release, report):
    """downloads.yaml rows must show the processors build-targets declares.

    ``split_release`` is the release parser the docs release check uses
    (os_freshness_sources._split_release), so both read rows the same way."""
    docs = config.docs or {}
    families = docs.get("families") or {}
    rel = f"sysmanage-docs/{docs.get('downloads', 'data/downloads.yaml')}"
    plats = product_platforms(config, set())
    for product in (downloads or {}).get("products") or []:
        pid = product.get("id")
        for fam in product.get("families") or []:
            spec = families.get(fam.get("id"))
            if not spec:
                continue
            for row in fam.get("rows") or []:
                _check_row(
                    config, report, rel, pid, fam, spec, row, plats, split_release
                )


def _check_row(config, report, rel, pid, fam, spec, row, plats, split_release):
    hit = split_release(spec, row.get("release"))
    shown = row_processors(row)
    if not hit or not shown:
        return
    os_id, value = hit
    compare = spec.get("compare")
    value = major_of(value) if compare == "major" else value
    declared = _declared_archs(plats, pid, os_id, value, compare)
    if not declared or declared == shown:
        return
    where = (
        f"{rel}: products -> {pid} -> families -> {fam.get('id')} -> rows -> "
        f"release {row.get('release')!r}"
    )
    name = _release_text(config, os_id, value)
    report.add(
        ERROR,
        f"Docs show different processors for {name} ({PRODUCT_NAMES.get(pid, pid)})",
        f"{where} shows [{', '.join(sorted(shown))}]; {TARGETS_FILE} declares "
        f"[{', '.join(sorted(declared))}].",
        "Ours: the download page promises different processors than we build.",
        [
            f"Edit {where}: make its channels' arches / chroots and its file labels "
            f"say {', '.join(sorted(declared))} -- or fix the channel in {TARGETS_FILE} "
            "if the docs are right.",
            RERUN_STEP,
        ],
    )
