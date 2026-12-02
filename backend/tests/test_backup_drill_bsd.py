# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A restore drill network on the BSD hypervisors (ROADMAP 27.2): bhyve and
vmm use the engine's pf plans (the BSD helper), KVM its nftables ones; pf
cannot follow DNS answers, so a BSD drill is always re-resolved."""

from types import SimpleNamespace

from backend.services import backup_drill as drills
from backend.services import backup_drill_net as drill_net

DRILL = "ab" * 16


class Virt:  # pylint: disable=too-few-public-methods
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if not name.startswith("build_"):
            raise AttributeError(name)
        return lambda *args: self.calls.append((name, args)) or {"plan": name}


def test_each_hypervisor_gets_its_own_drill_plans():
    virt = Virt()
    drills.drill_plan(virt, "kvm", "add", DRILL, ["80=1.2.3.4"])
    drills.drill_plan(virt, "bhyve", "add", DRILL, ["80=1.2.3.4"])
    drills.drill_plan(virt, "vmm", "remove", DRILL)
    drills.drill_plan(virt, "bhyve", "apply", DRILL, ["80=1.2.3.4"])
    assert virt.calls == [
        ("build_drill_firewall_add_plan", (DRILL, ["80=1.2.3.4"])),
        ("build_bsd_drill_firewall_add_plan", ("bhyve", DRILL, ["80=1.2.3.4"])),
        ("build_bsd_drill_firewall_remove_plan", ("vmm", DRILL)),
        ("build_bsd_drill_network_plan", ("bhyve", DRILL, ["80=1.2.3.4"])),
    ]


def test_no_plan_for_an_unknown_hypervisor_or_an_engine_without_one():
    assert drills.drill_plan(Virt(), "hyperv", "add", DRILL, []) is None
    assert drills.drill_plan(SimpleNamespace(), "bhyve", "remove", DRILL) is None


def test_pf_drills_are_always_re_resolved():
    caps = SimpleNamespace(
        virtualization_capabilities='{"kvm": {"dnsmasq_nftset": true}}'
    )
    assert drill_net.dns_mode(caps, "kvm") == "nftset"
    assert drill_net.dns_mode(caps, "bhyve") == "re-resolve"
    assert drill_net.dns_mode(caps, "vmm") == "re-resolve"
