# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Core of the OS freshness audit (scripts/check_os_freshness.py).

Reads build-targets.yaml into channels of Targets, models endoflife.date's
release cycles, and holds the Finding/Report types every check writes to.
"""

import datetime
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import yaml

ERROR = "ERROR"
WARNING = "WARNING"
NOTICE = "NOTICE"

ROLLING = "rolling"
PRODUCT_NAMES = {"server": "server (sysmanage)", "agent": "agent (sysmanage-agent)"}
REPO_DIRS = {
    "server": "sysmanage",
    "agent": "sysmanage-agent",
    "docs": "sysmanage-docs",
}
DEFAULT_WORKFLOW = ".github/workflows/build-and-release.yml"
TARGETS_FILE = "sysmanage/build-targets.yaml"
RERUN_STEP = "Run make os-freshness in sysmanage/ until it reports no errors."


class ConfigError(Exception):
    """build-targets.yaml is malformed."""


@dataclass
class Finding:
    """One audit result, printed in the plain numbered-fix style."""

    level: str
    title: str
    what: str
    whose: str
    steps: List[str] = field(default_factory=list)


@dataclass
class Report:
    """Every finding of one audit run."""

    findings: List[Finding] = field(default_factory=list)

    def add(self, level, title, what, whose, steps=None):
        """Record a finding."""
        self.findings.append(Finding(level, title, what, whose, list(steps or [])))

    def count(self, level):
        """How many findings have the given level."""
        return sum(1 for f in self.findings if f.level == level)

    def render(self):
        """The report as text, most severe first."""
        order = {ERROR: 0, WARNING: 1, NOTICE: 2}
        lines = []
        ranked = sorted(self.findings, key=lambda f: order.get(f.level, 3))
        for num, fnd in enumerate(ranked, start=1):
            lines.append(f"[{fnd.level}] {num}. {fnd.title}")
            lines.append(f"    What happened: {fnd.what}")
            lines.append(f"    Whose it is: {fnd.whose}")
            if fnd.steps:
                lines.append("    How to fix:")
                for snum, step in enumerate(fnd.steps, start=1):
                    lines.append(f"      {snum}. {step}")
            lines.append("")
        lines.append(
            f"OS freshness: {self.count(ERROR)} error(s), "
            f"{self.count(WARNING)} warning(s), {self.count(NOTICE)} notice(s)."
        )
        return "\n".join(lines)


@dataclass
class Target:
    """One release a channel builds for: native name -> (os, cycle)."""

    native: str
    os: str
    cycle: str
    archs: List[str]


@dataclass
class Channel:
    """One package channel from build-targets.yaml."""

    raw: dict
    targets: List[Target]

    def __getattr__(self, name):
        try:
            return self.__dict__["raw"][name]
        except KeyError as exc:
            raise AttributeError(name) from exc

    def get(self, key, default=None):
        """A raw build-targets.yaml field."""
        return self.raw.get(key, default)

    @property
    def pinned(self):
        """Pinned channels take part only in the end of life checks."""
        return bool(self.raw.get("pinned"))

    def names(self, os_map):
        """OS id -> native-name template."""
        names = dict(self.raw.get("names") or {})
        if not names and self.raw.get("os"):
            names = {self.raw["os"]: "{cycle}"}
        for os_id in names:
            if os_id not in os_map:
                raise ConfigError(f"channel {self.raw['id']}: unknown os {os_id}")
        return names

    def native_for(self, os_id, cycle, codename=None):
        """The native name this channel would give (os_id, cycle)."""
        template = (self.raw.get("names") or {}).get(os_id, "{cycle}")
        return template.replace("{cycle}", cycle).replace(
            "{codename}", codename or cycle
        )


@dataclass
class Config:
    """build-targets.yaml, normalized."""

    warning_days: int
    os: Dict[str, dict]
    channels: List[Channel]
    docs: dict
    # Server / agent differences listed on purpose (os_freshness_parity).
    differences: list = field(default_factory=list)


def _template_regex(template):
    pattern = re.escape(template)
    pattern = pattern.replace(re.escape("{cycle}"), r"(?P<cycle>.+)")
    pattern = pattern.replace(re.escape("{codename}"), r"(?P<codename>[A-Za-z]+)")
    return re.compile("^" + pattern + "$")


def _target_spec(value):
    """(archs, covers) from a targets map value."""
    if value is None:
        return [], None
    if isinstance(value, list):
        return [str(a) for a in value], None
    if isinstance(value, dict):
        covers = value.get("covers")
        return [str(a) for a in value.get("archs") or []], covers
    raise ConfigError(f"bad target value {value!r}")


def _parse_native(native, names):
    """(os, cycle-or-codename-marker) pairs a native name matches."""
    hits = []
    for os_id, template in names.items():
        match = _template_regex(template).match(native)
        if match:
            groups = match.groupdict()
            if "codename" in groups:
                hits.append((os_id, "codename:" + groups["codename"].lower()))
            else:
                hits.append((os_id, groups["cycle"]))
    return hits


def _covered_targets(raw, os_map, native, covers, archs):
    """The targets a ``covers:`` list names for one native target."""
    out = []
    for cov in covers:
        os_id, _, cycle = str(cov).partition(" ")
        if os_id not in os_map:
            raise ConfigError(f"channel {raw['id']}: unknown os in covers {cov!r}")
        out.append(Target(str(native), os_id, cycle, archs))
    return out


def _channel_targets(raw, os_map):
    chan = Channel(raw, [])
    names = chan.names(os_map)
    entries = raw.get("targets") or []
    if isinstance(entries, list):
        entries = {n: list(raw.get("archs") or []) for n in entries}
    for native, value in entries.items():
        if not isinstance(native, str):
            raise ConfigError(
                f"channel {raw['id']}: target {native!r} must be quoted "
                f"(YAML reads 3.20 as the number 3.2)"
            )
        archs, covers = _target_spec(value)
        if covers is not None:
            chan.targets.extend(_covered_targets(raw, os_map, native, covers, archs))
            continue
        hits = _parse_native(str(native), names)
        if not hits:
            raise ConfigError(
                f"channel {raw['id']}: target {native!r} matches none of {names}"
            )
        os_id, cycle = hits[0]
        chan.targets.append(Target(str(native), os_id, cycle, archs))
    return chan


def load_config(path):
    """Read and normalize build-targets.yaml."""
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    os_map = data.get("operating_systems") or {}
    if not os_map or not data.get("channels"):
        raise ConfigError(f"{path}: operating_systems and channels are required")
    channels = []
    seen = set()
    for raw in data["channels"]:
        for key in ("id", "product", "kind"):
            if key not in raw:
                raise ConfigError(f"{path}: a channel has no {key}: {raw!r}")
        if raw["id"] in seen:
            raise ConfigError(f"{path}: duplicate channel id {raw['id']}")
        seen.add(raw["id"])
        channels.append(_channel_targets(raw, os_map))
    return Config(
        int(data.get("warning_days", 60)),
        os_map,
        channels,
        data.get("docs") or {},
        data.get("differences") or [],
    )


def _to_date(value):
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        try:
            return datetime.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def version_key(text):
    """Sort key for release strings like 3.22, 14.4, 26.04, 2023."""
    return tuple(int(p) if p.isdigit() else 0 for p in re.split(r"[.-]", str(text)))


def major_of(cycle):
    """15.1 -> 15."""
    return str(cycle).split(".")[0]


class Lifecycle:
    """endoflife.date's cycles for one operating system."""

    def __init__(self, os_id, os_cfg, cycles, today):
        self.os_id = os_id
        self.cfg = os_cfg
        self.today = today
        pattern = os_cfg.get("cycle_pattern")
        regex = re.compile(pattern) if pattern else None
        self.cycles = [
            c for c in cycles if regex is None or regex.match(str(c.get("cycle", "")))
        ]

    @property
    def name(self):
        """Display name."""
        return self.cfg.get("name", self.os_id)

    def find(self, cycle):
        """The cycle record for a release, by cycle or codename marker."""
        if cycle.startswith("codename:"):
            word = cycle.split(":", 1)[1]
            for rec in self.cycles:
                code = str(rec.get("codename") or "").split()
                if code and code[0].lower() == word:
                    return rec
            return None
        for rec in self.cycles:
            if str(rec.get("cycle")) == cycle:
                return rec
        return None

    @staticmethod
    def codename_word(rec):
        """jammy for 'Jammy Jellyfish'."""
        code = str(rec.get("codename") or "").split()
        return code[0].lower() if code else None

    def eol_date(self, rec):
        """End of life as a date, or None when open-ended / unknown."""
        return _to_date(rec.get("eol"))

    def is_eol(self, rec):
        """True when the cycle's support has ended."""
        eol = rec.get("eol")
        if eol is True:
            return True
        if eol is False or eol is None:
            return False
        day = _to_date(eol)
        return day is not None and day <= self.today

    def released(self, rec):
        """True once the cycle's release date has passed."""
        day = _to_date(rec.get("releaseDate"))
        return day is None or day <= self.today

    def supported(self):
        """Released, non-EOL cycles, newest first."""
        recs = [r for r in self.cycles if self.released(r) and not self.is_eol(r)]
        return sorted(recs, key=self._newness, reverse=True)

    @staticmethod
    def _newness(rec):
        return (str(rec.get("releaseDate") or ""), version_key(rec.get("cycle")))

    def required(self, built=()):
        """Cycles the OS rule says must be built (records).  ``built``: the
        cycles the channels already build (point_per_major only)."""
        rule = self.cfg.get("rule", "all_supported")
        sup = self.supported()
        if rule == "all_supported":
            return sup
        if rule == "lts":
            return [r for r in sup if r.get("lts")]
        if rule == "newest":
            return sup[: int(self.cfg.get("count", 2))]
        if rule in ("newest_point_per_major", "point_per_major"):
            return self._point_per_major(sup, rule, {str(c) for c in built})
        return []

    @staticmethod
    def _point_per_major(sup, rule, built):
        """One point release per supported branch: the newest; or, for
        point_per_major, the one already built when it is still supported."""
        best: Dict[str, dict] = {}
        for rec in sup:  # newest first
            best.setdefault(major_of(rec["cycle"]), rec)
        if rule == "point_per_major":
            for rec in sup:
                if str(rec["cycle"]) in built:
                    best[major_of(rec["cycle"])] = rec
        return list(best.values())

    def rule_text(self):
        """The rule in plain words."""
        rule = self.cfg.get("rule", "all_supported")
        texts = {
            "all_supported": "every release that is not past end of life",
            "lts": "every LTS release that is not past end of life",
            "newest": f"the {self.cfg.get('count', 2)} newest releases",
            "newest_point_per_major": "the newest point release of every supported branch",
            "point_per_major": (
                "a supported point release of every supported branch (FreeBSD "
                "15 builds on the oldest, 15.1, and smoke-tests on the newest)"
            ),
            "pinned": "a pinned base: only its own end of life is checked",
            ROLLING: "rolling, no release numbers",
        }
        return texts.get(rule, rule)

    def label(self, rec):
        """'Ubuntu 24.04 (Noble Numbat)'."""
        text = f"{self.name} {rec.get('cycle')}"
        if rec.get("codename"):
            text += f" ({rec['codename']})"
        return text


def describe_eol(lc: Lifecycle, rec) -> str:
    """'ended 2026-04-01' / 'ends 2027-06-01' / 'has ended'."""
    day = lc.eol_date(rec)
    if day is None:
        return "has ended" if lc.is_eol(rec) else "has no announced end"
    verb = "ended" if day <= lc.today else "ends"
    return f"{verb} {day.isoformat()}"


def targets_by_product_os(config: Config, include_pinned=False):
    """(product, os) -> list of (channel, target)."""
    out: Dict[tuple, list] = {}
    for chan in config.channels:
        if chan.pinned and not include_pinned:
            continue
        for tgt in chan.targets:
            out.setdefault((chan.product, tgt.os), []).append((chan, tgt))
    return out


def find_target_record(lc: Optional[Lifecycle], tgt: Target):
    """The endoflife.date record of a target, or None."""
    if lc is None:
        return None
    return lc.find(tgt.cycle)
