# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Live build-service checks of the OS freshness audit.

* Fedora Copr: project chroots (public API) vs targets -> ERROR both ways
* Launchpad: PPA processors and published series vs targets -> ERROR both ways
* openSUSE Build Service: project repositories/architectures (API with
  OBS_USERNAME/OBS_PASSWORD) vs targets -> ERROR both ways; without
  credentials the public download mirror is read instead -> WARNING
* openSUSE Build Service build results (public API, no credentials):
  repositories whose last build is unresolvable / broken / failed, with
  OBS's reason ("nothing provides X") -> WARNING (a report, not a gate:
  this audit also gates releases, and the release is what fixes them)
"""

import os
import re

from defusedxml import ElementTree

from obs_build_status import BAD_STATES, explain, missing_names, parse_results
from os_freshness_core import ERROR, NOTICE, RERUN_STEP, TARGETS_FILE, WARNING
from os_freshness_steps import (
    copr_edit_url,
    launchpad_url,
    obs_package_repos_url,
    obs_repos_url,
)

COPR_API = "https://copr.fedorainfracloud.org/api_3/project?ownername={owner}&projectname={project}"
LP_API = "https://api.launchpad.net/devel/~{owner}/+archive/ubuntu/{ppa}"
OBS_API = "https://api.opensuse.org"
OBS_MIRROR = "https://download.opensuse.org/repositories/"
OBS_PUBLIC_RESULT = OBS_API + "/public/build/{project}/_result?package={package}"
WHOSE_SERVICE = (
    "Ours: a build-service setting no longer matches build-targets.yaml. Someone "
    "changed one side (the web UI or the file) and not the other."
)
_NOT_ARCH = {"noarch", "src", "repodata", "nosrc"}


def _unreachable(report, service, url, fetch):
    report.add(
        WARNING,
        f"{service} could not be read; its drift check was skipped",
        f"GET {url} failed: {fetch.errors.get(url, 'no answer')}.",
        "Probably nobody's: a network or service hiccup. If it repeats every week, "
        "the API moved and this script needs updating.",
        [
            "Re-run make os-freshness later; if it keeps failing, open the URL in a browser."
        ],
    )


# ------------------------------------------------------------------- Copr


def check_copr(config, fetch, report):
    """Copr chroots vs targets."""
    for chan in config.channels:
        if chan.kind != "copr":
            continue
        url = COPR_API.format(owner=chan.owner, project=chan.project)
        data = fetch.json(url)
        if not isinstance(data, dict) or "chroot_repos" not in data:
            _unreachable(report, f"Fedora Copr {chan.owner}/{chan.project}", url, fetch)
            continue
        live = set(data.get("chroot_repos") or {})
        declared = {f"{t.native}-{a}" for t in chan.targets for a in t.archs}
        _copr_diff(chan, sorted(live - declared), "live", report)
        _copr_diff(chan, sorted(declared - live), "declared", report)


def _group_chroots(chroots):
    groups = {}
    for name in chroots:
        base, _, arch = name.rpartition("-")
        groups.setdefault(base, []).append(arch)
    return groups


def _copr_diff(chan, chroots, side, report):
    for base, archs in sorted(_group_chroots(chroots).items()):
        boxes = ", ".join(f"{base}-{a}" for a in archs)
        settings = f"Fedora Copr: project {chan.project} -> Settings ({copr_edit_url(chan)}) -> Chroots"
        if side == "live":
            title = f"Copr {chan.project} builds {boxes}, which build-targets.yaml does not declare"
            what = (
                f"The live Copr project {chan.owner}/{chan.project} has chroot(s) {boxes} "
                f"enabled; {TARGETS_FILE} channel {chan.id} does not list them."
            )
            steps = [
                f"{settings}: uncheck {boxes}, then Update -- if they should not be built.",
                f"Or, if they should: edit {TARGETS_FILE}: channel {chan.id} -> targets -> "
                f"{base}: add {', '.join(archs)}.",
            ]
        else:
            title = f"Copr {chan.project} does not build {boxes}, which build-targets.yaml declares"
            what = (
                f"{TARGETS_FILE} channel {chan.id} declares {boxes}; the live Copr project "
                f"{chan.owner}/{chan.project} does not have them enabled."
            )
            steps = [
                f"{settings}: check {boxes}, then Update -- if they should be built.",
                f"Or, if they should not: edit {TARGETS_FILE}: channel {chan.id} -> targets -> "
                f"{base}: remove {', '.join(archs)}.",
            ]
        report.add(ERROR, title, what, WHOSE_SERVICE, steps + [RERUN_STEP])


# -------------------------------------------------------------- Launchpad


def _lp_collection(fetch, url, max_pages=20):
    entries = []
    for _ in range(max_pages):
        data = fetch.json(url)
        if not isinstance(data, dict):
            return None if not entries else entries
        entries.extend(data.get("entries") or [])
        url = data.get("next_collection_link")
        if not url:
            break
    return entries


def check_launchpad(config, fetch, report):
    """PPA processors and published series vs targets."""
    for chan in config.channels:
        if chan.kind != "launchpad":
            continue
        base = LP_API.format(owner=chan.owner, ppa=chan.ppa)
        procs = _lp_collection(fetch, base + "/processors")
        if procs is None:
            _unreachable(report, f"{chan.title}", base + "/processors", fetch)
        else:
            _lp_processors(chan, {p.get("name") for p in procs}, report)
        pub_url = base + "?ws.op=getPublishedSources&status=Published"
        pubs = _lp_collection(fetch, pub_url)
        if pubs is None:
            _unreachable(report, f"{chan.title}", pub_url, fetch)
            continue
        _lp_series(chan, pubs, report)


def _lp_processors(chan, live, report):
    declared = set(chan.get("processors") or [])
    edit = f"Launchpad: {launchpad_url(chan, '/+edit')} -> Processors"
    for name in sorted(live - declared):
        report.add(
            ERROR,
            f"{chan.title} builds on {name}, which build-targets.yaml does not declare",
            f"The PPA has processor {name} enabled; {TARGETS_FILE} channel {chan.id} "
            f"processors lists {', '.join(sorted(declared))}.",
            WHOSE_SERVICE,
            [
                f"{edit}: uncheck {name}, then Save -- if it should not be built.",
                f"Or edit {TARGETS_FILE}: channel {chan.id} -> processors: add {name}.",
                RERUN_STEP,
            ],
        )
    for name in sorted(declared - live):
        report.add(
            ERROR,
            f"{chan.title} does not build on {name}, which build-targets.yaml declares",
            f"{TARGETS_FILE} channel {chan.id} declares processor {name}; the PPA does "
            f"not have it enabled.",
            WHOSE_SERVICE,
            [
                f"{edit}: check {name}, then Save -- if it should be built.",
                f"Or edit {TARGETS_FILE}: channel {chan.id} -> processors: remove {name}.",
                RERUN_STEP,
            ],
        )


def _lp_series(chan, pubs, report):
    published = {}
    package = chan.ppa
    for ent in pubs:
        series = str(ent.get("distro_series_link") or "").rstrip("/").rsplit("/", 1)[-1]
        if ent.get("source_package_name") and series:
            published.setdefault(series, []).append(
                f"{ent['source_package_name']} {ent.get('source_package_version', '')}".strip()
            )
    declared = {t.native for t in chan.targets}
    for series in sorted(set(published) - declared):
        report.add(
            ERROR,
            f"{chan.title} still publishes for {series}, which build-targets.yaml does not declare",
            f"Published in the PPA for {series}: {', '.join(published[series])}. "
            f"{TARGETS_FILE} channel {chan.id} does not declare {series}, so nothing "
            f"will update these packages again; users on {series} keep a stale build.",
            WHOSE_SERVICE,
            [
                f"Launchpad: {launchpad_url(chan, '/+delete-packages')} -> filter on {series} "
                f"-> select the {package} uploads -> Delete Packages (deletion comment: series not supported).",
                f"Or, if {series} should be built: add it to {TARGETS_FILE} channel {chan.id} "
                f"and to the deploy-launchpad matrix.",
                RERUN_STEP,
            ],
        )
    for series in sorted(declared - set(published)):
        report.add(
            ERROR,
            f"{chan.title} has nothing published for {series}",
            f"{TARGETS_FILE} channel {chan.id} declares {series}, but the PPA has no "
            f"published source for it (never uploaded, failed, or superseded and deleted).",
            WHOSE_SERVICE,
            [
                f"Launchpad: {launchpad_url(chan, '/+packages')} -> check the {series} upload "
                f"and its build log.",
                "Re-run the release's deploy-launchpad job for that series.",
                RERUN_STEP,
            ],
        )


# -------------------------------------------------------------------- OBS


def _obs_channels(config):
    projects = {}
    for chan in config.channels:
        if chan.kind == "obs":
            projects.setdefault(chan.project, []).append(chan)
    return projects


def _declared_repos(chan):
    out = {}
    for tgt in chan.targets:
        out.setdefault(tgt.native, set()).update(tgt.archs)
    return out


def check_obs(config, fetch, report, env=None):
    """OBS repositories/architectures vs targets."""
    env = os.environ if env is None else env
    user, password = env.get("OBS_USERNAME"), env.get("OBS_PASSWORD")
    for project, chans in sorted(_obs_channels(config).items()):
        if user and password:
            _obs_api(project, chans, fetch, (user, password), report)
            continue
        report.add(
            NOTICE,
            f"OBS API not read for {project} (no credentials)",
            "OBS_USERNAME / OBS_PASSWORD are not set, so the project's _meta could not "
            "be read; the public download mirror was compared instead (repositories and "
            "processors only as far as published directories show them).",
            "Nobody's problem: credentials were not provided to this run.",
            [
                "Export OBS_USERNAME and OBS_PASSWORD (the os-freshness workflow passes the "
                "repository secrets of the same names) for the exact per-package check."
            ],
        )
        _obs_mirror(project, chans, fetch, report)


def _parse_project_meta(text):
    root = ElementTree.fromstring(text)
    repos = {}
    for repo in root.findall("repository"):
        repos[repo.get("name")] = {a.text for a in repo.findall("arch") if a.text}
    return repos


def _build_flags(text):
    """[(state, repository or None, arch or None)] of a _meta's <build> flags."""
    if not text:
        return []
    build = ElementTree.fromstring(text).find("build")
    if build is None:
        return []
    return [
        (flag.tag, flag.get("repository"), flag.get("arch"))
        for flag in build
        if flag.tag in ("enable", "disable")
    ]


def _builds(flag_sets, repo, arch):
    """Whether OBS builds repo/arch: the project's flags, then the package's
    (which override them); within one _meta the most specific flag wins
    (repository and arch, then one of them, then neither), disable on a tie.
    The web UI shows a disabled one as a red circle with a slash."""
    state = "enable"
    for flags in flag_sets:
        best = None
        for tag, frepo, farch in flags:
            if frepo not in (None, repo) or farch not in (None, arch):
                continue
            rank = (frepo is not None) + (farch is not None), tag == "disable"
            if best is None or rank > best[0]:
                best = (rank, tag)
        if best is not None:
            state = best[1]
    return state == "enable"


def _apply_disables(repos, project_text, package_text=None):
    """The repository -> architectures OBS actually builds for a package."""
    flag_sets = [_build_flags(project_text), _build_flags(package_text)]
    out = {
        name: {arch for arch in archs if _builds(flag_sets, name, arch)}
        for name, archs in repos.items()
    }
    return {k: v for k, v in out.items() if v}


def _obs_api(project, chans, fetch, auth, report):
    url = f"{OBS_API}/source/{project}/_meta"
    text = fetch.text(url, auth=auth)
    if not text:
        _unreachable(report, f"OBS project {project}", url, fetch)
        return
    repos = _parse_project_meta(text)
    for chan in chans:
        purl = f"{OBS_API}/source/{project}/{chan.package}/_meta"
        ptext = fetch.text(purl, auth=auth)
        live = _apply_disables(repos, text, ptext)
        _obs_diff(
            chan.id,
            f"{project}/{chan.package}",
            live,
            _declared_repos(chan),
            ERROR,
            obs_package_repos_url(project, chan.package),
            report,
        )


def _mirror_dirs(text):
    return list(re.findall(r'href="\./([^"/]+)/"', text or ""))


def _obs_mirror(project, chans, fetch, report):
    base = OBS_MIRROR + project.replace(":", ":/") + "/"
    text = fetch.text(base)
    if not text:
        _unreachable(report, f"OBS public mirror for {project}", base, fetch)
        return
    live = {}
    for repo in _mirror_dirs(text):
        listing = fetch.text(base + repo + "/")
        live[repo] = {d for d in _mirror_dirs(listing) if d not in _NOT_ARCH}
    declared = {}
    for chan in chans:
        for repo, archs in _declared_repos(chan).items():
            declared.setdefault(repo, set()).update(archs)
    _obs_diff(
        ", ".join(c.id for c in chans),
        f"{project} (public mirror)",
        live,
        declared,
        WARNING,
        obs_repos_url(project),
        report,
    )


def _obs_diff(chan_ids, label, live, declared, level, ui_url, report):
    ui = f"openSUSE Build Service: {ui_url}"
    for repo in sorted(set(live) - set(declared)):
        report.add(
            level,
            f"OBS {label} has repository {repo}, which build-targets.yaml does not declare",
            f"OBS {label} builds repository {repo} ({', '.join(sorted(live[repo])) or 'no processors'}); "
            f"{TARGETS_FILE} channel(s) {chan_ids} do not list it.",
            WHOSE_SERVICE,
            [
                f"{ui} -> repository {repo}: Delete (or disable the build flag) -- if it should not be built.",
                f"Or edit {TARGETS_FILE}: channel(s) {chan_ids} -> targets: add {repo!r} with its covers.",
                RERUN_STEP,
            ],
        )
    for repo in sorted(set(declared) - set(live)):
        report.add(
            level,
            f"OBS {label} has no repository {repo}, which build-targets.yaml declares",
            f"{TARGETS_FILE} channel(s) {chan_ids} declare repository {repo}; OBS {label} "
            f"does not build it.",
            WHOSE_SERVICE,
            [
                f"{ui} -> Add from a Distribution: add {repo} -- if it should be built.",
                f"Or edit {TARGETS_FILE}: channel(s) {chan_ids} -> targets: remove {repo!r}.",
                RERUN_STEP,
            ],
        )
    for repo in sorted(set(declared) & set(live)):
        for arch in sorted(declared[repo] - live[repo]):
            report.add(
                level,
                f"OBS {label} repository {repo} does not build {arch}",
                f"{TARGETS_FILE} channel(s) {chan_ids} declare {repo} on {arch}; OBS {label} "
                f"builds it only on {', '.join(sorted(live[repo])) or 'nothing'}.",
                WHOSE_SERVICE,
                [
                    f"{ui} -> repository {repo} -> Edit: check architecture {arch} -- if it should be built.",
                    f"Or edit {TARGETS_FILE}: channel(s) {chan_ids} -> targets -> {repo!r}: remove {arch}.",
                    RERUN_STEP,
                ],
            )
        for arch in sorted(live[repo] - declared[repo]):
            report.add(
                level,
                f"OBS {label} repository {repo} builds {arch}, which build-targets.yaml does not declare",
                f"OBS {label} builds {repo} on {arch}; {TARGETS_FILE} channel(s) {chan_ids} "
                f"list only {', '.join(sorted(declared[repo]))}.",
                WHOSE_SERVICE,
                [
                    f"{ui} -> repository {repo} -> Edit: uncheck architecture {arch} -- if it should not be built.",
                    f"Or edit {TARGETS_FILE}: channel(s) {chan_ids} -> targets -> {repo!r}: add {arch}.",
                    RERUN_STEP,
                ],
            )


def check_obs_results(config, fetch, report):
    """Last OBS build of each obs channel's package: why any repository failed.

    The public build API needs no credentials.  WARNING only: the weekly run
    reports, and the release that would fix a spec must not be blocked by
    the previous release's unresolvable builds.
    """
    for project, chans in sorted(_obs_channels(config).items()):
        for chan in chans:
            _check_obs_channel_results(project, chan, fetch, report)


def _check_obs_channel_results(project, chan, fetch, report):
    """One obs channel's last build results: a finding per bad repository."""
    url = OBS_PUBLIC_RESULT.format(project=project, package=chan.package)
    text = fetch.text(url)
    if not text:
        _unreachable(
            report, f"OBS build results of {project}/{chan.package}", url, fetch
        )
        return
    try:
        rows = parse_results(text, chan.package)
    except ElementTree.ParseError as exc:
        fetch.errors[url] = f"not XML: {exc}"
        _unreachable(
            report, f"OBS build results of {project}/{chan.package}", url, fetch
        )
        return
    for repo, arch, state, details in rows:
        if state in BAD_STATES:
            _obs_build_finding(project, chan, (repo, arch, state, details), report)


def _obs_build_whose(state, details):
    if state == "failed":
        return "Ours: the build itself ran and failed (spec, sources or a test)."
    if state == "broken":
        return "Ours: the sources committed to the OBS package are unusable."
    if missing_names(details, indirect=False):
        return "Ours: the spec asks for a name this distribution does not carry."
    return (
        "OBS project setup: a package OBS pulled in needs something this "
        "repository lacks (often its update repository is not in the path)."
    )


def _obs_build_finding(project, chan, row, report):
    repo, arch, state, details = row
    names = missing_names(details)
    title = f"OBS {project}/{chan.package} {repo}/{arch} is {state}"
    if names:
        title += f" (nothing provides {', '.join(names)})"
    log = (
        f"https://build.opensuse.org/package/live_build_log/{project}/"
        f"{chan.package}/{repo}/{arch}"
    )
    report.add(
        WARNING,
        title,
        f"OBS's last build of {chan.package} for {repo} on {arch} ended {state}"
        + (f": {details}" if details else "")
        + ".",
        _obs_build_whose(state, details),
        [
            explain(state, details),
            f"Build log: {log} ; package page: "
            f"{obs_package_repos_url(project, chan.package)}",
            "Release again: deploy-obs uploads the spec (installer/opensuse/) and "
            "waits for the result.",
            RERUN_STEP,
        ],
    )
