# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A restore drill's allow-list (ROADMAP 27.2): names resolved for both
families when the drill starts, grouped by port; a destination the drill
cannot do without that has no address refuses the drill, which never runs
on an open network; the source's own package sources, never guessed."""

import json
from types import SimpleNamespace

import pytest

from backend.services import backup_drill_net as drill_net
from backend.services import package_sources

WANTS = {
    "storage": [("nas.lab", 8443)],
    "packages": [("archive.ubuntu.com", 80), ("10.0.0.9", 80)],
    "server": [("sm.lab", 443)],
}
ADDRS = {"nas.lab": ["10.0.0.5", "fd00::5"], "sm.lab": ["10.0.0.2"],
         "archive.ubuntu.com": ["91.189.91.81", "2620:2d:4000:1::101"],
         "10.0.0.9": ["10.0.0.9"]}  # fmt: skip


def _resolver(host, _port):
    if host not in ADDRS:
        raise OSError("no such name")
    return ADDRS[host]


def test_both_families_grouped_by_port_and_names_for_the_dns():
    allow, dns, report = drill_net.allow_list(WANTS, _resolver)
    assert allow == ["80=10.0.0.9,2620:2d:4000:1::101,91.189.91.81", "443=10.0.0.2",
                     "8443=10.0.0.5,fd00::5"]  # fmt: skip
    # An address is no name: only names go to the drill network's DNS.
    assert dns == ["80=archive.ubuntu.com", "443=sm.lab", "8443=nas.lab"]
    assert report["storage"][0]["addresses"] == ["10.0.0.5", "fd00::5"]


@pytest.mark.parametrize("purpose", ["storage", "packages", "server"])
def test_a_destination_without_an_address_refuses_the_drill(purpose):
    wants = dict(WANTS, **{purpose: [("gone.invalid", 443)]})
    with pytest.raises(drill_net.DrillNetRefused, match="open network"):
        drill_net.allow_list(wants, _resolver)


def test_re_resolving_adds_only_what_is_new_and_merging_keeps_everything():
    applied = ["80=91.189.91.81"]
    more = drill_net.new_addresses(["80=archive.ubuntu.com"], applied,
                                   lambda h, p: ["91.189.91.81", "91.189.91.82"])  # fmt: skip
    assert more == ["80=91.189.91.82"]
    assert drill_net.merge(applied, more) == ["80=91.189.91.81,91.189.91.82"]


def test_the_dns_mode_follows_the_hypervisors_dnsmasq():
    def host(caps):
        return SimpleNamespace(virtualization_capabilities=json.dumps(caps))

    assert drill_net.dns_mode(host({"kvm": {"dnsmasq_nftset": True}})) == "nftset"
    assert drill_net.dns_mode(host({"kvm": {}})) == "re-resolve"
    assert drill_net.dns_mode(None) == "re-resolve"


def test_package_sources_unknown_local_and_unreachable():
    def host(sources):
        return SimpleNamespace(package_sources=sources)

    assert package_sources.destinations(host(None)) == (None, [])
    found, refused = package_sources.destinations(host(json.dumps([
        {"url": "https://ppa.example.com/x"}, {"url": "file:/srv/repo"},
        {"url": "http://mirror.lab:8080/ubuntu"}, {"url": "mirror+file:/etc/m"},
    ])))  # fmt: skip
    assert found == [("ppa.example.com", 443), ("mirror.lab", 8080)]
    assert refused == ["mirror+file:/etc/m"]
