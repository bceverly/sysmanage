# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Repository checks of the OS freshness audit.

* a CI workflow matrix (or snapcraft / Flatpak file) in either repo that lists
  different releases than build-targets.yaml -> ERROR
* the docs' release lists (sysmanage-docs/data/downloads.yaml and
  capabilities.yaml) that disagree with build-targets.yaml -> ERROR
"""

import re
from pathlib import Path

import yaml

from os_freshness_core import (
    DEFAULT_WORKFLOW,
    ERROR,
    NOTICE,
    PRODUCT_NAMES,
    REPO_DIRS,
    RERUN_STEP,
    TARGETS_FILE,
    major_of,
    targets_by_product_os,
    version_key,
)
from os_freshness_steps import source_path, source_where

WHOSE_DRIFT = (
    "Ours: two copies of the same list were edited separately. Nothing upstream "
    "changed; pick the right list and make the other match."
)
_TOKEN = re.compile(r"\d+(?:\.\d+)?")


def _load_yaml(path, keep_strings):
    with open(path, encoding="utf-8") as fh:
        if keep_strings:
            # BaseLoader keeps every scalar a string, so 3.20 stays "3.20".
            return yaml.load(fh, Loader=yaml.BaseLoader)  # nosec B506
        return yaml.safe_load(fh)


def _sorted(values):
    return sorted(values, key=version_key)


def _without_digest(value):
    """'alpine:3.22@sha256:...' -> 'alpine:3.22'.  Workflows pin container
    images to a digest (hardening, 2026-12-28); build-targets.yaml names the
    release, and a digest is a build detail, not a different release."""
    return str(value).split("@sha256:", 1)[0]


def matrix_values(workflow, src):
    """Values of src['key'] in the job's strategy.matrix (None: no such job),
    with any image digest removed."""
    job = (workflow.get("jobs") or {}).get(src["job"])
    if job is None:
        return None
    matrix = ((job.get("strategy") or {}).get("matrix")) or {}
    values = []
    where = src.get("where") or {}
    top = matrix.get(src["key"])
    if isinstance(top, list) and not where:
        values.extend(_without_digest(v) for v in top)
    for entry in matrix.get("include") or []:
        if not isinstance(entry, dict) or src["key"] not in entry:
            continue
        if all(str(entry.get(k)) == str(v) for k, v in where.items()):
            values.append(_without_digest(entry[src["key"]]))
    return values


class RepoFiles:
    """Reads files from the three checkouts; remembers which are absent."""

    def __init__(self, paths):
        self.paths = paths
        self.cache = {}
        self.absent = set()

    def root(self, repo):
        """The checkout directory, or None when absent."""
        path = self.paths.get(repo)
        if path is None or not Path(path).is_dir():
            self.absent.add(repo)
            return None
        return Path(path)

    def load(self, repo, rel, keep_strings=True):
        """Parsed YAML of repo/rel; None if the repo is absent; {} if no file."""
        root = self.root(repo)
        if root is None:
            return None
        full = root / rel
        key = (str(full), keep_strings)
        if key not in self.cache:
            self.cache[key] = _load_yaml(full, keep_strings) if full.is_file() else {}
        return self.cache[key]


def check_sources(config, files: RepoFiles, report):
    """Compare every channel source with the channel's targets."""
    for chan in config.channels:
        for src in chan.get("sources") or []:
            _check_source(chan, src, files, report)


def _declared_values(chan, src):
    if src.get("compare") == "major":
        return {major_of(t.native) for t in chan.targets}
    return {t.native for t in chan.targets}


def _check_source(chan, src, files, report):
    rel = src.get("file") or DEFAULT_WORKFLOW
    data = files.load(src["repo"], rel)
    if data is None:
        return
    shown = source_path(src)
    if not data:
        report.add(
            ERROR,
            f"{shown} is missing (channel {chan.id})",
            f"{TARGETS_FILE} channel {chan.id} reads {source_where(src)} from {shown}, "
            f"but the file is not there.",
            "Ours: the file moved or was renamed, and build-targets.yaml still names the old path.",
            [
                f"Edit {TARGETS_FILE}: channel {chan.id} -> sources: fix the file path.",
                RERUN_STEP,
            ],
        )
        return
    if src.get("job"):
        values = matrix_values(data, src)
        if values is None:
            report.add(
                ERROR,
                f"{shown} has no job {src['job']} (channel {chan.id})",
                f"{TARGETS_FILE} channel {chan.id} reads the matrix of job {src['job']} in "
                f"{shown}, and the workflow has no such job.",
                "Ours: the job was renamed or removed; build-targets.yaml still names it.",
                [
                    f"Edit {TARGETS_FILE}: channel {chan.id} -> sources: name the job that builds it now.",
                    RERUN_STEP,
                ],
            )
            return
    else:
        values = [str(data.get(src["key"]))] if src["key"] in data else []
    found = set(values)
    if src.get("compare") == "major":
        found = {major_of(v) for v in found}
    _compare(chan, src, shown, found, _declared_values(chan, src), report)


def _compare(chan, src, shown, found, declared, report):
    if found == declared:
        return
    extra = _sorted(found - declared)
    missing = _sorted(declared - found)
    steps = [
        "Decide which list is right (the end of life findings in this report say "
        "which releases are current)."
    ]
    if missing:
        steps.append(
            f"Edit {shown}: {source_where(src)}: add {', '.join(missing)} -- or "
            f"edit {TARGETS_FILE}: channel {chan.id} -> targets: remove them."
        )
    if extra:
        steps.append(
            f"Edit {TARGETS_FILE}: channel {chan.id} -> targets: add {', '.join(extra)} -- "
            f"or edit {shown}: {source_where(src)}: remove them."
        )
    steps.append(RERUN_STEP)
    report.add(
        ERROR,
        f"{shown} disagrees with build-targets.yaml (channel {chan.id})",
        f"{shown} {source_where(src)} lists [{', '.join(_sorted(found))}]; "
        f"{TARGETS_FILE} channel {chan.id} declares [{', '.join(_sorted(declared))}]. "
        f"Only in build-targets.yaml: [{', '.join(missing)}]; only in the "
        f"{'workflow' if src.get('job') else 'file'}: [{', '.join(extra)}].",
        WHOSE_DRIFT,
        steps,
    )


def absent_notices(files: RepoFiles, report):
    """One notice per checkout that was not there."""
    for repo in sorted(files.absent):
        report.add(
            NOTICE,
            f"{REPO_DIRS.get(repo, repo)} checkout not found; its checks were skipped",
            f"No directory at {files.paths.get(repo)}, so nothing in "
            f"{REPO_DIRS.get(repo, repo)} was compared with build-targets.yaml.",
            "Nobody's problem: the checkout was not provided to this run.",
            [
                f"Pass --{repo}-repo PATH (or check {REPO_DIRS.get(repo, repo)} out "
                f"beside sysmanage) to include it."
            ],
        )


# ------------------------------------------------------------------- docs


def _declared_for(config, products, os_id, compare):
    groups = targets_by_product_os(config)
    out = set()
    for product in products:
        for _, tgt in groups.get((product, os_id), []):
            if not tgt.cycle.startswith("codename:"):
                out.add(major_of(tgt.cycle) if compare == "major" else tgt.cycle)
    return out


def _split_release(spec, text):
    """(os, value) from a docs row release, or None for rows with no number."""
    text = str(text).replace(" LTS", "").strip()
    if not re.search(r"\d", text):
        return None
    for prefix, os_id in (spec.get("prefixes") or {}).items():
        if text.startswith(prefix.strip()):
            return os_id, text[len(prefix.strip()) :].strip()
    if spec.get("os"):
        return spec["os"], text
    return None


def _norm(spec, value):
    return major_of(value) if spec.get("compare") == "major" else value


def _family_oses(spec):
    if spec.get("os"):
        return [spec["os"]]
    return list((spec.get("prefixes") or {}).values())


def check_docs(config, files: RepoFiles, report):
    """Compare sysmanage-docs/data release lists with build-targets.yaml."""
    docs = config.docs or {}
    families = docs.get("families") or {}
    if not families:
        return
    downloads = files.load(
        "docs", docs.get("downloads", "data/downloads.yaml"), keep_strings=False
    )
    if downloads is None:
        return
    _check_downloads(config, docs, families, downloads or {}, report)
    caps = files.load(
        "docs", docs.get("capabilities", "data/capabilities.yaml"), keep_strings=False
    )
    _check_capabilities(config, docs, families, caps or {}, report)


def _check_downloads(config, docs, families, downloads, report):
    rel = f"sysmanage-docs/{docs.get('downloads', 'data/downloads.yaml')}"
    for product in downloads.get("products") or []:
        pid = product.get("id")
        fams = {f.get("id"): f for f in product.get("families") or []}
        for fid, spec in families.items():
            listed = _listed_releases(spec, (fams.get(fid) or {}).get("rows") or [])
            for os_id in _family_oses(spec):
                declared = _declared_for(config, [pid], os_id, spec.get("compare"))
                docs_set = listed.get(os_id, set())
                where = f"{rel}: products -> {pid} -> families -> {fid} -> rows"
                _docs_compare(
                    config,
                    where,
                    PRODUCT_NAMES.get(pid, pid),
                    os_id,
                    docs_set,
                    declared,
                    report,
                )


def _listed_releases(spec, rows):
    """os -> normalized releases the docs rows of one family show."""
    listed = {}
    for row in rows:
        hit = _split_release(spec, row.get("release"))
        if hit:
            listed.setdefault(hit[0], set()).add(_norm(spec, hit[1]))
    return listed


def _check_capabilities(config, docs, families, caps, report):
    rel = f"sysmanage-docs/{docs.get('capabilities', 'data/capabilities.yaml')}"
    rows = {r.get("id"): r for r in caps.get("releases") or []}
    for fid, spec in families.items():
        row = rows.get(fid)
        if row is None:
            continue
        text = str(row.get("releases") or "")
        for os_id in _family_oses(spec):
            segment = _capability_segment(spec, os_id, text)
            tokens = {_norm(spec, t) for t in _TOKEN.findall(segment)}
            if not tokens:
                continue
            declared = _declared_for(
                config, ["server", "agent"], os_id, spec.get("compare")
            )
            where = f"{rel}: releases -> {fid} -> releases ({text!r})"
            _compare_capability(
                config, where, os_id, "newer" in segment, tokens, declared, report
            )


def _compare_capability(config, where, os_id, open_ended, tokens, declared, report):
    """One capabilities.yaml segment against the declared releases.

    An open-ended segment ("X or newer") is compared on its floor only."""
    if open_ended and declared:
        low = _sorted(declared)[0]
        floor = _sorted(tokens)[0]
        if low != floor:
            _docs_compare(
                config, where, "server and agent", os_id, {floor}, {low}, report
            )
        return
    _docs_compare(config, where, "server and agent", os_id, tokens, declared, report)


def _capability_segment(spec, os_id, text):
    prefixes = spec.get("prefixes") or {}
    if not prefixes:
        return text
    for segment in text.split(";"):
        for prefix, pos in prefixes.items():
            if pos == os_id and segment.strip().startswith(prefix.strip()):
                return segment
    return ""


def _docs_compare(config, where, who, os_id, docs_set, declared, report):
    if docs_set == declared:
        return
    name = (config.os.get(os_id) or {}).get("name", os_id)
    missing = _sorted(declared - docs_set)
    extra = _sorted(docs_set - declared)
    steps = []
    if missing:
        steps.append(
            f"Edit {where}: add {name} {', '.join(missing)} (built, but the docs do not say so)."
        )
    if extra:
        steps.append(
            f"Edit {where}: remove {name} {', '.join(extra)} -- or, if it is really built, "
            f"add it to the right channel in {TARGETS_FILE}."
        )
    steps.append("If capabilities.yaml changed, run make matrix in sysmanage-docs.")
    steps.append(RERUN_STEP)
    report.add(
        ERROR,
        f"Docs disagree with build-targets.yaml on {name} ({who})",
        f"{where} lists {name} [{', '.join(_sorted(docs_set))}]; {TARGETS_FILE} "
        f"declares [{', '.join(_sorted(declared))}] for the {who}.",
        "Ours: the public docs promise a different release list than we build.",
        steps,
    )
