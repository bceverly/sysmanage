# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Numbered fix steps for the OS freshness audit.

Every step names the exact file (with its repo) or web UI path, so a failing
audit says what to change and where, not just what is wrong.
"""

from os_freshness_core import (
    DEFAULT_WORKFLOW,
    REPO_DIRS,
    TARGETS_FILE,
    Channel,
    major_of,
)


def copr_edit_url(chan: Channel):
    """Copr project settings page."""
    return f"https://copr.fedorainfracloud.org/coprs/{chan.owner}/{chan.project}/edit/"


def obs_repos_url(project):
    """OBS project repositories page."""
    return f"https://build.opensuse.org/repositories/{project}"


def obs_package_repos_url(project, package):
    """OBS package build-flag page."""
    return f"https://build.opensuse.org/package/repositories/{project}/{package}"


def launchpad_url(chan: Channel, suffix=""):
    """Launchpad PPA page."""
    return f"https://launchpad.net/~{chan.owner}/+archive/ubuntu/{chan.ppa}{suffix}"


def source_path(src):
    """repo-dir/relative/path of a source."""
    return f"{REPO_DIRS.get(src.get('repo'), src.get('repo'))}/{src.get('file') or DEFAULT_WORKFLOW}"


def source_where(src):
    """'job X -> strategy.matrix -> key' (or top-level key) text."""
    if src.get("job"):
        where = f"job {src['job']} -> strategy.matrix"
        if src.get("where"):
            cond = ", ".join(f"{k}: {v}" for k, v in src["where"].items())
            where += f" -> include (entries with {cond})"
        return f"{where} -> {src['key']}"
    return f"top-level key {src['key']}"


def _fill(text, **values):
    for key, val in values.items():
        text = text.replace("{" + key + "}", str(val))
    return text


def _channel_archs(chan: Channel, os_id):
    archs = []
    for tgt in chan.targets:
        if tgt.os == os_id:
            for arch in tgt.archs:
                if arch not in archs:
                    archs.append(arch)
    return archs


def _source_value(src, native):
    return major_of(native) if src.get("compare") == "major" else native


def _shares_major(chan: Channel, native, exclude=None):
    return any(
        major_of(t.native) == major_of(native) and t.native != exclude
        for t in chan.targets
    )


def add_steps(chan: Channel, os_id, os_name, cycle, native):
    """Steps that add one release to one channel."""
    steps = []
    archs = _channel_archs(chan, os_id)
    arch_text = ", ".join(archs) if archs else "the same processors as the others"
    if chan.kind == "copr":
        boxes = ", ".join(f"{native}-{a}" for a in archs) or native
        steps.append(
            f"Fedora Copr: project {chan.project} -> Settings ({copr_edit_url(chan)}) "
            f"-> Chroots: check {boxes}, then Update."
        )
    elif chan.kind == "obs":
        steps.append(
            f"openSUSE Build Service: project {chan.project} -> Repositories "
            f"({obs_repos_url(chan.project)}) -> Add from a Distribution: {os_name} "
            f"{cycle}, architectures {arch_text}; name the repository {native}."
        )
    elif chan.kind == "launchpad":
        steps.append(
            f"Launchpad needs no setting for a new series ({launchpad_url(chan)}); the "
            f"next upload names it, so only the workflow matrix below changes."
        )
    for src in chan.get("sources") or []:
        if src.get("compare") == "major" and _shares_major(chan, native):
            continue
        steps.append(_source_step(src, "add", _source_value(src, native)))
    for text in chan.get("add_steps") or []:
        steps.append(_fill(text, native=native, cycle=cycle, os_name=os_name))
    steps.append(
        f"Edit {TARGETS_FILE}: channel {chan.id} -> targets: add {native!r}"
        + (f" with processors {arch_text}." if archs else ".")
    )
    return steps


def remove_steps(chan: Channel, tgt, os_name):
    """Steps that drop one release from one channel."""
    steps = []
    native = tgt.native
    if chan.kind == "copr":
        boxes = ", ".join(f"{native}-{a}" for a in tgt.archs) or native
        steps.append(
            f"Fedora Copr: project {chan.project} -> Settings ({copr_edit_url(chan)}) "
            f"-> Chroots: uncheck {boxes}, then Update."
        )
    elif chan.kind == "obs":
        steps.append(
            f"openSUSE Build Service: project {chan.project} -> Repositories "
            f"({obs_repos_url(chan.project)}) -> repository {native}: Delete (the "
            f"repository is shared by every package in {chan.project})."
        )
    elif chan.kind == "launchpad":
        steps.append(
            f"Launchpad: {launchpad_url(chan, '/+delete-packages')} -> select the "
            f"{native} uploads -> Delete Packages."
        )
    for src in chan.get("sources") or []:
        if src.get("compare") == "major" and _shares_major(
            chan, native, exclude=native
        ):
            continue
        action = "replace" if chan.pinned else "remove"
        steps.append(_source_step(src, action, _source_value(src, native)))
    for text in chan.get("remove_steps") or []:
        steps.append(_fill(text, native=native, cycle=tgt.cycle, os_name=os_name))
    steps.append(
        f"Edit {TARGETS_FILE}: channel {chan.id} -> targets: remove {native!r}."
    )
    return steps


def _source_step(src, action, value):
    if action == "replace":
        return (
            f"Edit {source_path(src)}: {source_where(src)}: replace {value!r} with a "
            f"supported release (rebuild and test on it)."
        )
    if not src.get("job"):
        verb = (
            "set it to" if action == "add" else "set it to a supported value instead of"
        )
    else:
        verb = "add" if action == "add" else "remove"
    return f"Edit {source_path(src)}: {source_where(src)}: {verb} {value!r}."


def docs_steps(config, product, os_id, value, action, present=()):
    """Steps that keep sysmanage-docs/data in line with a target change.

    ``present`` holds the product's other releases of this OS: a docs row that
    lists only a major number (FreeBSD "14") already covers a new 14.x.
    """
    docs = config.docs or {}
    steps = []
    adding = action == "add"
    for family, spec in (docs.get("families") or {}).items():
        shown = _docs_display(spec, os_id, value)
        if shown is None:
            continue
        by_major = spec.get("compare") == "major"
        if by_major and adding and major_of(value) in {major_of(p) for p in present}:
            continue
        caveat = (
            " (unless another release of that branch remains)"
            if by_major and not adding
            else ""
        )
        steps.append(
            f"Edit sysmanage-docs/{docs.get('downloads', 'data/downloads.yaml')}: "
            f"products -> {product} -> families -> {family} -> rows: "
            f"{'add' if adding else 'remove'} the release {shown!r} row{caveat}."
        )
        steps.append(
            f"Edit sysmanage-docs/{docs.get('capabilities', 'data/capabilities.yaml')}: "
            f"releases -> {family} -> releases: {'add' if adding else 'remove'} "
            f"{shown!r}{caveat}, then run make matrix in sysmanage-docs."
        )
    return steps


def _docs_display(spec, os_id, value):
    if spec.get("os") == os_id:
        return major_of(value) if spec.get("compare") == "major" else value
    for prefix, pos in (spec.get("prefixes") or {}).items():
        if pos == os_id:
            return f"{prefix}{value}"
    return None
