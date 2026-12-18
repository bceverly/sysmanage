#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Check sysmanage/bundled-components.yaml, the inventory of everything the
server and agent packages bundle (ROADMAP 28.35, "Ship less").

    check_bundled_components.py [--agent-repo DIR] [--docs-repo DIR]

Fails (exit 1, with numbered fix steps) when:

  1. an entry breaks the schema the inventory's header describes;
  2. a pin an entry names is missing from its file, or two pins that must
     agree (``same: GROUP``) hold different values;
  3. every release an entry's ``needed_by`` names has left
     build-targets.yaml: nothing we build needs the bundle any more;
  4. an agent Python entry lists a release whose own Python qualifies by
     sysmanage-agent/installer/python/pinned_python.py's ``decide`` (run on
     the recorded facts, no OS image needed; needs --agent-repo);
  5. a pin in a package manifest of either repository has no entry (no new
     bundle without a reason);
  6. sysmanage-docs/data/bundled-components.yaml is not a copy of the
     inventory (needs --docs-repo).

Without --agent-repo the agent's pins, its manifests and check 4 are
skipped (`make lint` checks this repository only); the weekly
.github/workflows/os-freshness.yml passes both.  Standard library and
PyYAML only; never calls git or the network.
"""

import argparse
import importlib.util
import re
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
# pylint: disable=wrong-import-position
from os_freshness_core import ConfigError, load_config  # noqa: E402
from os_freshness_parity import norm_arch  # noqa: E402

# pylint: enable=wrong-import-position

SERVER_ROOT = HERE.parent
INVENTORY = "bundled-components.yaml"
DOCS_COPY = "data/bundled-components.yaml"
TARGETS = "build-targets.yaml"
PRODUCTS = ("server", "agent")
KINDS = ("runtime", "library", "tool", "service", "wheels")
REPO_NAMES = {"server": "sysmanage", "agent": "sysmanage-agent"}
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*\Z")
PIN_SUFFIX = r"(?:VERSION|URL|SHA256|SHA512|TAG|PYTHON|OPENSSL|RELEASE|TOOLCHAIN)"
STEM_RE = re.compile(r"^(.*?)_?" + PIN_SUFFIX + r"\Z", re.I)
SH_SCAN = re.compile(
    r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*_(?:VERSION|SHA256|SHA512|URL))="
    r"[\"']?(?:https?://|[0-9a-f]{6,}|[0-9])",
    re.M,
)
PINS_SCAN = re.compile(
    r"^([A-Z][A-Z0-9_]*_(?:VERSION|URL|SHA256|SHA512|TOOLCHAIN))=", re.M
)
PBS_SCAN = re.compile(r"^\s*(PBS_[A-Z]+)\s*=", re.M)
PS1_SCAN = re.compile(
    r"^\s*\$([A-Za-z]+(?:Version|Sha256|Release|OpenSSL))\s*=\s*[\"'][0-9a-f]",
    re.M,
)
YAML_ARCHIVE_SCAN = re.compile(
    r"^\s*(?:url|source):\s*(https?://\S+\.(?:tar\.\w+|tgz|zip))", re.M
)
WORKFLOW_SCAN = re.compile(
    r"^\s*([A-Z][A-Z0-9_]*_(?:SHA256|SHA512))\s*[:=]\s*[\"']?[0-9a-f]{64}", re.M
)
SKIP_PARTS = {"__pycache__", "dist", "node_modules", ".git"}
SKIP_NAMES = {"+BUILD_INFO"}
BINARY_SUFFIXES = {
    ".exe",
    ".png",
    ".svg",
    ".ico",
    ".jpg",
    ".gz",
    ".zip",
    ".pkg",
    ".pyc",
}


class Report:
    """Errors (fail), notices (informational) and the fix steps."""

    def __init__(self):
        self.errors = []
        self.notices = []

    def error(self, what, whose, steps):
        """One failure: what is wrong, whose problem it is, and the steps."""
        self.errors.append((what, whose, steps))

    def notice(self, text):
        """Informational; never fails."""
        self.notices.append(text)

    def render(self):
        """The report as text."""
        out = [f"NOTICE: {n}" for n in self.notices]
        for number, (what, whose, steps) in enumerate(self.errors, 1):
            out.append(f"\nERROR {number}: {what}")
            out.append(f"  Whose: {whose}")
            out.append("  Fix:")
            out += [f"    {i}. {step}" for i, step in enumerate(steps, 1)]
        return "\n".join(out)


INV_PATH = f"sysmanage/{INVENTORY}"
OURS = "ours -- the inventory and the packages disagree; no code is broken."
COPY_STEP = (
    f"Copy {INV_PATH} to sysmanage-docs/{DOCS_COPY}, then in sysmanage-docs run "
    "`make matrix` (it rewrites the bundle table on docs/security/how-we-build.html)."
)
COMMIT_STEP = (
    "Commit in sysmanage, in sysmanage-agent when a file there changed, and in "
    "sysmanage-docs."
)


# ---------------------------------------------------------------- loading


def load_inventory(root):
    """The inventory as a dict (raises OSError / yaml.YAMLError)."""
    with open(root / INVENTORY, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def repo_roots(server_root, agent_repo):
    """repo key -> checkout directory (absent when not given)."""
    roots = {"server": Path(server_root)}
    if agent_repo:
        roots["agent"] = Path(agent_repo)
    return roots


# ----------------------------------------------------------------- schema


def _need(entry, key, where, report, kind=str):
    value = entry.get(key)
    if value in (None, "", []) or not isinstance(value, kind):
        report.error(
            f"{where}: '{key}' is missing or not a {kind.__name__}.",
            OURS,
            [
                f"Edit {INV_PATH}: give {where} its '{key}' (see the schema in the file's header)."
            ],
        )
        return False
    return True


def _check_pins_shape(entry, where, report):
    pins = entry.get("pins")
    if pins in (None, []):
        if not entry.get("pin_unknown"):
            report.error(
                f"{where}: no pins and no pin_unknown.",
                OURS,
                [
                    f"Edit {INV_PATH}: list where {where}'s version is pinned, or say "
                    "why nothing pins it in pin_unknown."
                ],
            )
        return
    for pin in pins:
        if pin.get("repo") not in PRODUCTS or not pin.get("file"):
            report.error(
                f"{where}: a pin has no repo (server | agent) or no file: {pin}.",
                OURS,
                [f"Edit {INV_PATH}: give every pin of {where} a repo and a file."],
            )
        if pin.get("var") and pin.get("pattern"):
            report.error(
                f"{where}: a pin has both var and pattern: {pin}.",
                OURS,
                [f"Edit {INV_PATH}: keep one of var / pattern for that pin."],
            )


def _check_needed_shape(entry, where, report):
    needed = entry.get("needed_by")
    if needed == "always":
        _need(entry, "always_reason", where, report)
        return
    if not isinstance(needed, list) or not needed:
        report.error(
            f"{where}: needed_by must be a list of releases or 'always'.",
            OURS,
            [
                f"Edit {INV_PATH}: list the build-targets.yaml releases that need {where}."
            ],
        )


def check_schema(inventory, os_ids, report):
    """Check 1: the inventory's shape."""
    seen = set()
    for section in ("components", "build_tools"):
        for entry in inventory.get(section) or []:
            where = f"{section} entry {entry.get('id', '?')}"
            if not ID_RE.match(str(entry.get("id", ""))) or entry["id"] in seen:
                report.error(
                    f"{where}: id missing, malformed or used twice.",
                    OURS,
                    [f"Edit {INV_PATH}: give it a unique lower-case id."],
                )
            seen.add(entry.get("id"))
            _need(entry, "name", where, report)
            _need(entry, "watch", where, report)
            _check_pins_shape(entry, where, report)
            if section == "components":
                _check_component_shape(entry, where, os_ids, report)
            else:
                _need(entry, "used_for", where, report)
    if not inventory.get("components"):
        report.error(f"{INV_PATH} has no components.", OURS, [f"Restore {INV_PATH}."])


def _check_component_shape(entry, where, os_ids, report):
    if entry.get("product") not in PRODUCTS:
        report.error(
            f"{where}: product must be server or agent (one entry per product).",
            OURS,
            [
                f"Edit {INV_PATH}: split it into a server and an agent entry if both bundle it."
            ],
        )
    if entry.get("kind") not in KINDS:
        report.error(
            f"{where}: kind must be one of {', '.join(KINDS)}.",
            OURS,
            [f"Edit {INV_PATH}: set its kind."],
        )
    _need(entry, "reason", where, report)
    if _need(entry, "platforms", where, report, list):
        for plat in entry["platforms"]:
            if plat.get("os") != "all" and plat.get("os") not in os_ids:
                report.error(
                    f"{where}: platform os {plat.get('os')!r} is not an operating "
                    "system of build-targets.yaml.",
                    OURS,
                    [
                        f"Edit {INV_PATH}: use an id from sysmanage/{TARGETS} operating_systems."
                    ],
                )
    _check_needed_shape(entry, where, report)


# ------------------------------------------------------------------- pins


def pin_regex(pin):
    """The compiled regex whose group 1 is the pin's value (None: file-level)."""
    if pin.get("pattern"):
        return re.compile(pin["pattern"], re.M)
    var = pin.get("var")
    if not var:
        return None
    if var.startswith("$"):
        return re.compile(
            r"^\s*\$" + re.escape(var[1:]) + r"\s*=\s*[\"']([^\"']*)[\"']", re.M
        )
    name = re.escape(var)
    return re.compile(
        r"^\s*(?:export\s+)?" + name + r"(?:=[\"']?|\s*=\s*[\"'])([^\"'\s;#]*)", re.M
    )


def pin_label(pin):
    """repo/file var, for messages."""
    what = pin.get("var") or (
        f"pattern {pin['pattern']}" if pin.get("pattern") else "(whole file)"
    )
    return f"{REPO_NAMES[pin['repo']]}/{pin['file']} {what}"


def read_pin(pin, roots):
    """(found, value): found False when the file or the variable is missing."""
    path = roots[pin["repo"]] / pin["file"]
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False, None
    rx = pin_regex(pin)
    if rx is None:
        return True, None
    match = rx.search(text)
    return (True, match.group(1)) if match else (False, None)


def _all_pins(inventory):
    for section in ("components", "build_tools"):
        for entry in inventory.get(section) or []:
            for pin in entry.get("pins") or []:
                if pin.get("repo") in PRODUCTS and pin.get("file"):
                    yield entry, pin


def check_pins(inventory, roots, report):
    """Check 2: every pin is there, and pins that must agree do."""
    groups = {}
    skipped = 0
    for entry, pin in _all_pins(inventory):
        if pin["repo"] not in roots:
            skipped += 1
            continue
        found, value = read_pin(pin, roots)
        if not found:
            report.error(
                f"{entry['id']}: the pin {pin_label(pin)} is not there (file or variable missing).",
                "ours -- a package script moved or renamed its pin, or the inventory is wrong.",
                [
                    f"Find where {entry['id']}'s version is pinned now "
                    f"({REPO_NAMES[pin['repo']]}/{pin['file']} or its new home).",
                    f"Edit {INV_PATH}: point the pin at it, or remove the pin if the "
                    "component is no longer bundled.",
                    COPY_STEP,
                    COMMIT_STEP,
                ],
            )
        elif pin.get("same"):
            groups.setdefault(pin["same"], []).append((pin, value))
    for group, members in sorted(groups.items()):
        if len({value for _, value in members}) > 1:
            listing = "; ".join(f"{pin_label(p)} = {v}" for p, v in members)
            report.error(
                f"pins that must agree (same: {group}) differ: {listing}.",
                "ours -- one copy of a pinned version was moved without the others.",
                [
                    "Decide which version is right (normally the newest, checked against its upstream digest).",
                    "Set every file listed above to it (and its checksum beside it).",
                    "Run the tests of the repositories you changed.",
                    COMMIT_STEP,
                ],
            )
    if skipped:
        report.notice(
            f"{skipped} agent pin(s) not read: pass --agent-repo to check them."
        )


# ------------------------------------------------------------- retirement


def parse_need(text):
    """'freebsd 15 on riscv64,powerpc64le' -> (os, release, codename, procs)."""
    head, _, procs = str(text).partition(" on ")
    words = head.split()
    if len(words) < 2:
        raise ValueError(f"needed_by item {text!r} is not '<os> <release> [codename]'")
    codename = words[2] if len(words) > 2 else None
    wanted = {norm_arch(p) for p in procs.split(",") if p.strip()} - {None}
    return words[0], words[1], codename, wanted


def _release_matches(release, codename, cycle):
    if cycle == release or (codename and cycle == "codename:" + codename):
        return True
    return "." not in release and cycle.split(".")[0] == release


def _target_archs(chan, tgt):
    archs = tgt.archs or list(chan.get("processors") or chan.get("archs") or [])
    return {a for a in (norm_arch(x) for x in archs) if a}


def need_alive(config, product, need):
    """True when a build-targets.yaml channel of the product still builds it."""
    os_id, release, codename, wanted = need
    for chan in config.channels:
        if chan.product != product:
            continue
        for tgt in chan.targets:
            if tgt.os != os_id or not _release_matches(release, codename, tgt.cycle):
                continue
            if not wanted or wanted & _target_archs(chan, tgt):
                return True
    return False


def _retire_steps(entry):
    files = sorted(
        {f"{REPO_NAMES[p['repo']]}/{p['file']}" for p in entry.get("pins") or []}
    )
    return [
        f"Stop bundling it: remove {entry['name']} from the package builds that carry it "
        f"(its pins are in: {', '.join(files) or 'see pin_unknown'}).",
        f"Delete the entry '{entry['id']}' from {INV_PATH}.",
        COPY_STEP,
        COMMIT_STEP,
    ]


def _need_item_alive(entry, item, config, report):
    """True when one needed_by item is still built; reports it otherwise."""
    try:
        need = parse_need(item)
    except ValueError as exc:
        report.error(
            f"{entry['id']}: {exc}.",
            OURS,
            [f"Edit {INV_PATH}: fix that needed_by item."],
        )
        return False
    if need_alive(config, entry["product"], need):
        return True
    report.notice(
        f"{entry['id']}: '{item}' is no longer built (build-targets.yaml); "
        f"drop it from needed_by in {INV_PATH}."
    )
    return False


def check_retirement(inventory, config, report):
    """Check 3: a bundle whose every needing release has left build-targets.yaml."""
    for entry in inventory.get("components") or []:
        needed = entry.get("needed_by")
        if not isinstance(needed, list) or entry.get("product") not in PRODUCTS:
            continue
        alive = [
            item for item in needed if _need_item_alive(entry, item, config, report)
        ]
        if needed and not alive:
            report.error(
                f"{entry['id']} ({entry['product']}) is bundled only for releases that have "
                f"left sysmanage/{TARGETS}: {', '.join(map(str, needed))}.  The operating "
                "systems we still build for do not need it, so the bundle must go.",
                "ours -- a retired need; nothing is broken yet, but we keep patching a "
                "component no supported release uses.",
                _retire_steps(entry),
            )


# ------------------------------------------------------- pinned_python decide


def load_pinned_python(agent_root):
    """sysmanage-agent/installer/python/pinned_python.py as a module, or None."""
    path = agent_root / "installer" / "python" / "pinned_python.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("agent_pinned_python", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def decide_on_facts(module, release, fact):
    """pinned_python.decide() on a recorded (python, tls) fact, no OS image."""
    major, minor = (int(x) for x in str(fact["python"]).split(".")[:2])
    saved = module.probe
    module.probe = lambda _python: ((major, minor), str(fact["tls"]))
    try:
        return module.decide(release)
    finally:
        module.probe = saved


def check_decide(inventory, roots, report):
    """Check 4: a release listed as needing the agent's Python whose own qualifies."""
    entries = [e for e in inventory.get("components") or [] if e.get("system_python")]
    if not entries:
        return
    module = load_pinned_python(roots["agent"]) if "agent" in roots else None
    if module is None:
        report.notice("pinned_python.py decide not run: pass --agent-repo (check 4).")
        return
    for entry in entries:
        needed = (
            entry.get("needed_by") if isinstance(entry.get("needed_by"), list) else []
        )
        for release, fact in entry["system_python"].items():
            if release not in needed:
                report.error(
                    f"{entry['id']}: system_python names '{release}', which is not in its needed_by.",
                    OURS,
                    [
                        f"Edit {INV_PATH}: make the system_python keys the needed_by items."
                    ],
                )
                continue
            choice, why = decide_on_facts(module, release, fact)
            if choice == "system":
                report.error(
                    f"{entry['id']}: {release} is listed as needing the bundled Python, but "
                    f"pinned_python.py decides 'system' for its own ({why}).",
                    "ours -- the release no longer needs the bundle.",
                    [
                        "Confirm the release's python3 and OpenSSL (system_python's source).",
                        f"Stop bundling the Python for {release} (the package's dependency "
                        "or build choice), then remove it from needed_by and system_python "
                        f"in {INV_PATH}.",
                        COPY_STEP,
                        COMMIT_STEP,
                    ],
                )


# ------------------------------------------------------ manifests (check 5)


def _text_files(base):
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*")):
        if (
            not path.is_file()
            or SKIP_PARTS & set(path.parts)
            or path.name in SKIP_NAMES
        ):
            continue
        if path.suffix.lower() not in BINARY_SUFFIXES:
            yield path


def _read(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _scan_installer_file(path, text):
    found = set()
    if path.name == "pins":
        found |= set(PINS_SCAN.findall(text))
    else:
        found |= set(SH_SCAN.findall(text))
    found |= set(PBS_SCAN.findall(text))
    found |= {"$" + name for name in PS1_SCAN.findall(text)}
    if path.suffix in (".yaml", ".yml"):
        found |= {
            "archive " + url.rsplit("/", 1)[-1]
            for url in YAML_ARCHIVE_SCAN.findall(text)
        }
    return found


def manifest_pins(root):
    """(file, var) of every pin in this checkout's package manifests."""
    found = set()
    for path in _text_files(root / "installer"):
        rel = path.relative_to(root).as_posix()
        if rel == "installer/openbao/bao-sha256.txt":
            continue
        found |= {(rel, var) for var in _scan_installer_file(path, _read(path))}
    bao = root / "installer" / "openbao" / "bao-sha256.txt"
    for line in _read(bao).splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            found.add(("installer/openbao/bao-sha256.txt", "artifact " + parts[1]))
    for rel in ("scripts/buildAirGapBundle.sh",):
        found |= {(rel, var) for var in SH_SCAN.findall(_read(root / rel))}
    for path in sorted((root / ".github" / "workflows").glob("*.yml")):
        rel = path.relative_to(root).as_posix()
        found |= {(rel, var) for var in WORKFLOW_SCAN.findall(_read(path))}
    return found


def _stem(var):
    name = var.lstrip("$")
    match = STEM_RE.match(name)
    return (match.group(1) if match else name).lower()


def covered(inventory, repo, rel, var):
    """True when an inventory pin owns (repo, rel, var)."""
    shared = set(inventory.get("shared_files") or [])
    for _entry, pin in _all_pins(inventory):
        if pin["file"] != rel or (pin["repo"] != repo and rel not in shared):
            continue
        # A whole-file or pattern pin owns the file; an archive or checksum
        # line ("artifact ...", "archive ...") is owned by any pin on its file.
        if not pin.get("var") or " " in var:
            return True
        if _stem(pin["var"]) == _stem(var):
            return True
    return False


def check_manifests(inventory, roots, report):
    """Check 5: no pin in a package manifest without an inventory entry."""
    for repo, root in sorted(roots.items()):
        for rel, var in sorted(manifest_pins(root)):
            if covered(inventory, repo, rel, var):
                continue
            report.error(
                f"{REPO_NAMES[repo]}/{rel} pins {var}, and {INV_PATH} has no entry for it.",
                "ours -- a component was vendored or pinned without saying why "
                "(the review rule: no new bundle without a reason).",
                [
                    "If it ships in a package: add a components entry to "
                    f"{INV_PATH} with its reason (why the operating system cannot provide "
                    "it), the releases that need it (needed_by), this pin and its watch "
                    "('none' if nothing updates it).",
                    f"If it is used only to build: add it under build_tools in {INV_PATH}.",
                    "If it is not needed at all: remove the pin and what uses it.",
                    COPY_STEP,
                    COMMIT_STEP,
                ],
            )


# ------------------------------------------------------------ docs copy


def check_docs_copy(server_root, docs_repo, report):
    """Check 6: the docs' copy equals the inventory."""
    if not docs_repo:
        report.notice("docs copy not compared: pass --docs-repo (check 6).")
        return
    copy = Path(docs_repo) / DOCS_COPY
    source = (Path(server_root) / INVENTORY).read_bytes()
    if not copy.is_file() or copy.read_bytes() != source:
        report.error(
            f"sysmanage-docs/{DOCS_COPY} is not a copy of {INV_PATH}.",
            "ours -- the published bundle list is out of date; no code is broken.",
            [COPY_STEP, "Commit in sysmanage-docs."],
        )


# ------------------------------------------------------------------ main


def run(server_root, agent_repo=None, docs_repo=None):
    """All checks; returns the Report."""
    report = Report()
    server_root = Path(server_root)
    try:
        inventory = load_inventory(server_root)
        config = load_config(server_root / TARGETS)
    except (OSError, yaml.YAMLError, ConfigError) as exc:
        report.error(
            f"cannot read {INV_PATH} or sysmanage/{TARGETS}: {exc}",
            OURS,
            [f"Fix the YAML in {INV_PATH} (or sysmanage/{TARGETS}) so it parses."],
        )
        return report
    roots = repo_roots(server_root, agent_repo)
    check_schema(inventory, set(config.os), report)
    check_pins(inventory, roots, report)
    check_retirement(inventory, config, report)
    check_decide(inventory, roots, report)
    check_manifests(inventory, roots, report)
    check_docs_copy(server_root, docs_repo, report)
    return report


def main(argv=None):
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument(
        "--agent-repo", help="sysmanage-agent checkout (agent pins, check 4)"
    )
    parser.add_argument("--docs-repo", help="sysmanage-docs checkout (check 6)")
    parser.add_argument("--root", default=str(SERVER_ROOT), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    report = run(args.root, args.agent_repo, args.docs_repo)
    text = report.render()
    if text:
        print(text)
    if report.errors:
        print(f"\n[FAIL] {INV_PATH}: {len(report.errors)} problem(s); fix steps above.")
        return 1
    print(
        f"[OK] {INV_PATH}: every bundle has a reason, a pin and a release that needs it."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
