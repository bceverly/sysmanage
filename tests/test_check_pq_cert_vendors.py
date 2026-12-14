# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The post-quantum certificate vendor watch (28.29), offline."""

import importlib
import json
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

watch = importlib.import_module("check_pq_cert_vendors")
core = importlib.import_module("pq_cert_vendors_watch")

FEED = "https://vendor.example/feed.xml"
PAGE = "https://vendor.example/pq"
RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>b</title>
{items}</channel></rss>"""
ITEM = "<item><title>{title}</title><link>{link}</link><guid>{link}</guid><description>{body}</description></item>"
ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>tag:v1</id><title>v1.0.0</title><link rel="alternate" href="https://g/v1"/>
<content type="html">Adds ML-DSA issuance</content></entry>
<entry><id>tag:v0</id><title>v0.9.0</title><link href="https://g/v0"/><content>bug fixes</content></entry>
</feed>"""
HTML = """<html><head><script>var x = "quantum";</script><style>.q{}</style></head>
<body><nav>Menu</nav><p>Post-quantum certificates: not yet.</p>
<div>Pricing &amp; plans</div><p>ML-DSA   is   planned.</p><!-- quantum --></body></html>"""


def _rss(*items):
    return RSS.format(
        items="".join(ITEM.format(title=t, link=l, body=b) for t, l, b in items)
    )


def _vendors(tmp_path, **over):
    entry = {
        "id": "acme_ca",
        "name": "Acme CA",
        "trust": "public",
        "status": "announced",
        "products": "MTCs",
        "target_date": "2027-02-28",
        "issuer_patterns": ["Acme"],
        "sources": [
            {
                "url": FEED,
                "kind": "feed",
                "match": "(?i)quantum|ml-dsa",
                "watch": "posts",
            },
            {
                "url": PAGE,
                "kind": "page",
                "match": "(?i)quantum|ml-dsa",
                "watch": "page",
            },
        ],
        "last_reviewed": "2026-12-14",
    }
    entry.update(over)
    path = tmp_path / "vendors.yaml"
    path.write_text(yaml.safe_dump({"vendors": [entry]}), encoding="utf-8")
    return path


def _run(tmp_path, answers, today="2026-12-20", record=False, vendors=None):
    offline = tmp_path / "answers.json"
    offline.write_text(json.dumps(answers), encoding="utf-8")
    args = watch.parse_args(
        [
            "--vendors",
            str(vendors or _vendors(tmp_path)),
            "--state",
            str(tmp_path / "state.json"),
            "--offline",
            str(offline),
            "--today",
            today,
        ]
        + (["--record"] if record else [])
    )
    status, report, state = watch.run(args)
    if record:
        watch.write_state(args.state, state)
    return status, report


def _titles(report, level="ERROR"):
    return [f.title for f in report.findings if f.level == level]


BASE = {
    FEED: _rss(
        ("Post-quantum plans", "https://v/1", "MTC"), ("Pricing", "https://v/2", "")
    ),
    PAGE: HTML,
}


def test_page_text_drops_markup_scripts_and_whitespace():
    assert core.page_lines(HTML, "(?i)quantum|ml-dsa") == [
        "Post-quantum certificates: not yet.",
        "ML-DSA is planned.",
    ]


def test_feeds_keep_only_matching_entries_rss_and_atom():
    rss = core.feed_entries(BASE[FEED], "(?i)quantum")
    assert [e["id"] for e in rss] == ["https://v/1"]
    atom = core.feed_entries(ATOM, "(?i)ml-dsa")
    assert [(e["id"], e["link"]) for e in atom] == [("tag:v1", "https://g/v1")]
    assert core.feed_entries(ATOM, "(?i)ml-dsa", titles_only=True) == []
    with pytest.raises(core.SourceError):
        core.feed_entries("<html><body>no</body></html>")


def test_recorded_sources_that_read_the_same_pass(tmp_path):
    assert _run(tmp_path, BASE, record=True)[0] == 0
    status, report = _run(tmp_path, BASE)
    assert status == 0, report.render()


def test_a_never_recorded_source_fails(tmp_path):
    status, report = _run(tmp_path, BASE)
    assert status == 1
    assert _titles(report) == ["Acme CA: source never recorded"] * 2


def test_a_new_matching_feed_entry_fails_with_numbered_steps(tmp_path):
    _run(tmp_path, BASE, record=True)
    newer = dict(
        BASE,
        **{
            FEED: _rss(
                ("ML-DSA certificates now available", "https://v/3", ""),
                ("Post-quantum plans", "https://v/1", "MTC"),
            )
        },
    )
    status, report = _run(tmp_path, newer)
    assert status == 1
    finding = report.findings[0]
    assert finding.title == "Acme CA: a watched source changed"
    assert "ML-DSA certificates now available" in finding.what
    assert any(
        "pq_certificate_vendors.yaml -> vendors -> acme_ca" in s for s in finding.steps
    )
    assert any("make pq-cert-vendors-record" in s for s in finding.steps)


def test_a_feed_rolling_off_old_or_unrelated_entries_is_not_a_change(tmp_path):
    _run(tmp_path, BASE, record=True)
    rolled = dict(BASE, **{FEED: _rss(("Our new office", "https://v/9", ""))})
    assert _run(tmp_path, rolled)[0] == 0


def test_a_changed_page_line_fails_but_markup_churn_does_not(tmp_path):
    _run(tmp_path, BASE, record=True)
    churn = dict(
        BASE,
        **{
            PAGE: HTML.replace("<nav>Menu</nav>", "<nav>Home | Menu</nav>").replace(
                '"quantum"', '"nonce-123 quantum"'
            )
        },
    )
    assert _run(tmp_path, churn)[0] == 0
    changed = dict(BASE, **{PAGE: HTML.replace("not yet.", "available now.")})
    status, report = _run(tmp_path, changed)
    assert status == 1
    assert "available now." in report.findings[0].what
    assert "not yet." in report.findings[0].what


def test_an_announced_date_that_passed_fails(tmp_path):
    _run(tmp_path, BASE, record=True, today="2026-12-14")
    status, report = _run(tmp_path, BASE, today="2027-03-01")
    assert status == 1
    assert "Acme CA: the announced date passed" in _titles(report)


def test_a_date_passing_after_the_status_changed_is_fine(tmp_path):
    vendors = _vendors(tmp_path, status="available")
    _run(tmp_path, BASE, record=True, vendors=vendors)
    assert _run(tmp_path, BASE, today="2027-03-01", vendors=vendors)[0] == 0


def test_an_entry_unreviewed_for_90_days_fails(tmp_path):
    vendors = _vendors(tmp_path, target_date=None, last_reviewed="2026-09-01")
    _run(tmp_path, BASE, record=True, vendors=vendors)
    status, report = _run(tmp_path, BASE, today="2026-12-14", vendors=vendors)
    assert status == 1
    assert _titles(report) == ["Acme CA: not reviewed for 104 days"]


def test_an_unreachable_source_warns_and_keeps_its_recorded_copy(tmp_path):
    _run(tmp_path, BASE, record=True)
    status, report = _run(tmp_path, {PAGE: HTML}, record=True)
    assert status == 0
    assert _titles(report, "WARNING") == ["Acme CA: source could not be read"]
    state = json.loads((tmp_path / "state.json").read_text())["sources"]
    assert f"acme_ca {FEED}" in state  # not forgotten because it was down once


def test_a_malformed_vendor_file_fails(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("vendors:\n  - id: x\n    name: X\n", encoding="utf-8")
    status, report = _run(tmp_path, BASE, vendors=bad)
    assert status == 1
    assert _titles(report) == ["The vendor list could not be read"]


def test_the_shipped_list_and_its_recorded_state_agree():
    """Every source in the shipped list has a recorded copy (CI's first run
    would otherwise fail with "never recorded")."""
    vendors = watch.load_vendors(watch.VENDORS_FILE)
    state = watch.load_state(watch.STATE_FILE)
    listed = {watch.state_key(v, s) for v in vendors for s in v["sources"]}
    assert listed <= set(state)
    ids = {v["id"] for v in vendors}
    assert {
        "letsencrypt",
        "google_trust_services",
        "digicert",
        "sectigo",
        "globalsign",
        "aws_private_ca",
        "microsoft_adcs",
        "smallstep",
        "hashicorp_vault_pki",
        "openbao_pki",
        "ejbca",
    } <= ids
