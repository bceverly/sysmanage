# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The name shown for a discovered device is its own, when it has one.

Production, 2026-11-28: an iPhone showed as "iPhone" (what iOS sends in
DHCP to hide the owner's name) although it announced
"Lindas-iPhone-16-pro.local" over mDNS, beside dozens of random UUID names.
"""

from backend.persistence.models.asset_discovery import display_name


def _n(name, source="mdns"):
    return {"name": name, "source": source, "seen_at": None}


def test_the_devices_own_name_beats_the_generic_one():
    names = [
        _n("iPhone", "dhcp"),
        _n("45b264dc-be05-46e9-b4f1-931bd9beae0a.local"),
        _n("Lindas-iPhone-16-pro.local"),
    ]
    assert display_name(names) == "Lindas-iPhone-16-pro.local"


def test_random_uuid_names_are_never_shown():
    names = [_n("45b264dc-be05-46e9-b4f1-931bd9beae0a.local"), _n("Watch", "dhcp")]
    assert display_name(names) == "Watch"


def test_mac_style_labels_give_way_too():
    assert display_name([_n("78B8628370DA.local"), _n("kitchen-echo.local")]) == (
        "kitchen-echo.local"
    )


def test_a_generic_name_is_still_shown_when_it_is_all_there_is():
    assert display_name([_n("iPhone", "dhcp")]) == "iPhone"
    assert display_name([]) is None


def test_the_most_trusted_own_name_wins():
    assert display_name([_n("desk7", "dhcp"), _n("desk7-old.local")]) == "desk7"


def test_reverse_dns_never_beats_a_devices_own_name():
    # the Watch got opensuse's old address, and its PTR with it
    names = [_n("Watch", "dhcp"), _n("opensuse.theeverlys.com", "ptr")]
    assert display_name(names) == "Watch"
    assert (
        display_name([_n("opensuse.theeverlys.com", "ptr")])
        == "opensuse.theeverlys.com"
    )


def test_the_device_name_is_what_it_calls_its_services():
    from backend.persistence.models.asset_discovery import (  # pylint: disable=import-outside-toplevel
        device_name,
    )

    evidence = {"mdns_instances": ["HP Color LaserJet MFP M477fnw (DE2F63)"]}
    assert device_name(evidence) == "HP Color LaserJet MFP M477fnw (DE2F63)"
    assert device_name({}) is None and device_name(None) is None
