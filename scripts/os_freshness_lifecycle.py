# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""End of life checks of the OS freshness audit.

* a declared release past its end of life -> ERROR
* a release the OS rule says we must build, declared by no channel -> ERROR
* a declared release within warning_days of its end of life -> WARNING
* a pinned base with newer supported releases available -> NOTICE
"""

from os_freshness_core import (
    ERROR,
    NOTICE,
    PRODUCT_NAMES,
    RERUN_STEP,
    ROLLING,
    TARGETS_FILE,
    WARNING,
    Lifecycle,
    describe_eol,
    targets_by_product_os,
)
from os_freshness_steps import add_steps, docs_steps, remove_steps

WHOSE_CALENDAR = (
    "Not a bug in the code. The upstream release calendar moved and our build "
    "list has not caught up; updating it is ours (Bryan's) to do."
)


def check_lifecycle(config, lifecycles, report):
    """Run every end of life check."""
    for chan in config.channels:
        for tgt in chan.targets:
            _check_target(config, lifecycles, chan, tgt, report)
    _check_missing(config, lifecycles, report)


def _docs_remove(config, chan, tgt, rec):
    """Docs steps for dropping a release; pinned bases are not in the docs."""
    if chan.pinned:
        return []
    return docs_steps(config, chan.product, tgt.os, rec["cycle"], "remove")


def _rule(config, os_id):
    return (config.os.get(os_id) or {}).get("rule", "all_supported")


def _check_target(config, lifecycles, chan, tgt, report):
    rule = _rule(config, tgt.os)
    if rule == ROLLING:
        return
    lc = lifecycles.get(tgt.os)
    if lc is None:
        return  # the failed endoflife.date read is reported on its own
    rec = lc.find(tgt.cycle)
    product = PRODUCT_NAMES.get(chan.product, chan.product)
    if rec is None:
        _unknown_release(lc, chan, tgt, report)
        return
    if lc.is_eol(rec):
        _past_eol(config, lc, chan, tgt, rec, report)
        return
    if rule == "newest" and not chan.pinned and rec not in lc.required():
        report.add(
            ERROR,
            f"{lc.label(rec)} is out of support by our rule ({chan.title}, {product})",
            f"The rule for {lc.name} is: {lc.rule_text()}. Newer releases came out, "
            f"so {lc.label(rec)} is no longer one of them, yet channel {chan.id} still "
            f"builds it (endoflife.date: support {describe_eol(lc, rec)}).",
            WHOSE_CALENDAR,
            remove_steps(chan, tgt, lc.name)
            + _docs_remove(config, chan, tgt, rec)
            + [RERUN_STEP],
        )
        return
    _eol_warning(config, lc, chan, tgt, rec, report)
    if chan.pinned or rule == "pinned":
        _newer_notice(lc, chan, tgt, rec, report)


def _unknown_release(lc, chan, tgt, report):
    shown = tgt.cycle.split(":", 1)[-1]
    known = ", ".join(str(r.get("cycle")) for r in lc.supported()) or "none"
    source = (
        f"https://endoflife.date/api/{lc.cfg.get('eol_product')}.json"
        if lc.cfg.get("eol_product")
        else f"{TARGETS_FILE} operating_systems -> {lc.os_id} -> cycles"
    )
    report.add(
        ERROR,
        f"{lc.name} {shown} in channel {chan.id} is not a release endoflife.date knows",
        f"{TARGETS_FILE} channel {chan.id} target {tgt.native!r} maps to {lc.name} "
        f"{shown}, which {source} does not list. Supported releases there: {known}.",
        "Ours: a typo or a stale name in build-targets.yaml (or a release so new "
        "endoflife.date has not added it yet).",
        [
            f"Edit {TARGETS_FILE}: channel {chan.id} -> targets: correct {tgt.native!r} "
            f"(or its covers: entry) to a release endoflife.date lists.",
            RERUN_STEP,
        ],
    )


def _past_eol(config, lc, chan, tgt, rec, report):
    product = PRODUCT_NAMES.get(chan.product, chan.product)
    replace = [
        lc.label(r)
        for r in lc.required()
        if not any(t.os == tgt.os and lc.find(t.cycle) is r for t in chan.targets)
    ]
    hint = (
        f" Supported releases not built by this channel: {', '.join(replace)}."
        if replace
        else ""
    )
    report.add(
        ERROR,
        f"{lc.label(rec)} is past end of life ({chan.title}, {product})",
        f"endoflife.date says support for {lc.label(rec)} {describe_eol(lc, rec)}, "
        f"but channel {chan.id} still builds for it as {tgt.native!r}.{hint}",
        WHOSE_CALENDAR,
        remove_steps(chan, tgt, lc.name)
        + _docs_remove(config, chan, tgt, rec)
        + [RERUN_STEP],
    )


def _eol_warning(config, lc, chan, tgt, rec, report):
    day = lc.eol_date(rec)
    if day is None:
        return
    left = (day - lc.today).days
    if left > config.warning_days:
        return
    product = PRODUCT_NAMES.get(chan.product, chan.product)
    report.add(
        WARNING,
        f"{lc.label(rec)} reaches end of life in {left} day(s) ({chan.title}, {product})",
        f"endoflife.date says support for {lc.label(rec)} ends {day.isoformat()}; "
        f"channel {chan.id} builds for it as {tgt.native!r}. Nothing fails yet; on "
        f"{day.isoformat()} this becomes an error.",
        WHOSE_CALENDAR,
        [
            "Plan the switch now: when support ends, do these steps "
            "(earlier is fine once its replacement builds):"
        ]
        + remove_steps(chan, tgt, lc.name)
        + _docs_remove(config, chan, tgt, rec),
    )


def _newer_notice(lc: Lifecycle, chan, tgt, rec, report):
    newest = ""
    for other in chan.targets:
        orec = lc.find(other.cycle) if other.os == tgt.os else None
        if orec is not None:
            newest = max(newest, str(orec.get("releaseDate") or ""))
    if str(rec.get("releaseDate") or "") < newest:
        return  # the channel's newest target carries the notice
    candidates = [
        r
        for r in lc.supported()
        if str(r.get("releaseDate") or "") > newest
        and (lc.cfg.get("rule") != "lts" or r.get("lts"))
    ]
    if not candidates:
        return
    report.add(
        NOTICE,
        f"{chan.title} is pinned to {lc.label(rec)}; newer releases exist",
        f"Channel {chan.id} builds on {tgt.native!r} ({lc.label(rec)}, support "
        f"{describe_eol(lc, rec)}). Newer supported releases: "
        f"{', '.join(lc.label(r) for r in candidates)}. Not a failure.",
        "Nobody's problem yet; a heads-up so the move is planned, not forced.",
        [],
    )


def _check_missing(config, lifecycles, report):
    groups = targets_by_product_os(config)
    for (product, os_id), pairs in sorted(groups.items()):
        lc = lifecycles.get(os_id)
        if lc is None or _rule(config, os_id) in (ROLLING, "pinned"):
            continue
        have = {id(lc.find(t.cycle)) for _, t in pairs if lc.find(t.cycle) is not None}
        channels = []
        for chan, _ in pairs:
            if chan not in channels:
                channels.append(chan)
        built = [t.cycle for _, t in pairs]
        for rec in lc.required(built):
            if id(rec) not in have:
                _missing(config, lc, product, os_id, rec, channels, report)


def _missing(config, lc, product, os_id, rec, channels, report):
    steps = []
    code = Lifecycle.codename_word(rec)
    many = len(channels) > 1
    if many:
        steps.append(
            "Add it to every channel below that should carry it (they are the "
            f"{product} channels that already build {lc.name}):"
        )
    for chan in channels:
        native = chan.native_for(os_id, str(rec["cycle"]), code)
        chan_steps = add_steps(chan, os_id, lc.name, rec["cycle"], native)
        if many:
            chan_steps = [f"[{chan.id}] {s}" for s in chan_steps]
        steps.extend(chan_steps)
    present = [t.cycle for c in channels for t in c.targets if t.os == os_id]
    steps.extend(docs_steps(config, product, os_id, rec["cycle"], "add", present))
    steps.append(RERUN_STEP)
    pname = PRODUCT_NAMES.get(product, product)
    report.add(
        ERROR,
        f"{lc.label(rec)} is supported but the {pname} is not built for it",
        f"endoflife.date lists {lc.label(rec)} (released {rec.get('releaseDate')}, "
        f"support {describe_eol(lc, rec)}). The rule for {lc.name} is: "
        f"{lc.rule_text()}. No {product} channel in {TARGETS_FILE} declares it.",
        WHOSE_CALENDAR,
        steps,
    )
