# 28.16 Platform parity: server and Pro+ engine audit (read-only, 2026-12-13)

Scope: /home/bceverly/dev/sysmanage (backend/, frontend/src/) and
/home/bceverly/dev/sysmanage-professional-plus (module-source engines + plugin-src).
NFS backup transport ignored.  Agent-side behavior is only noted ("AGENT") where a
server feature depends on it; the agent auditor owns that side.

Paths below: `be/` = /home/bceverly/dev/sysmanage/backend, `fe/` =
/home/bceverly/dev/sysmanage/frontend/src, `pp/` =
/home/bceverly/dev/sysmanage-professional-plus/module-source.

## 0. The root cause behind most gaps: how a host names its OS

From the agent (`sysmanage-agent/.../collection/os_info_collection.py:640-673`, `:79-98`):

* `host.platform` = "Linux" | "macOS" | "Windows" | "FreeBSD" | "OpenBSD" | "NetBSD" (never "Darwin" from a current agent).
* Linux `host.platform_release` = os-release NAME **with a trailing " Linux" cut off** + " " + VERSION_ID:
  "Ubuntu 24.04", "Debian GNU/Linux 12", "Fedora 41", **"Red Hat Enterprise 9.4"**, **"Rocky 9.5"**, "AlmaLinux 9.5",
  "Oracle Linux Server 9.4", **"Amazon 2023"**, "openSUSE Leap 15.6", **"SLES 15.6"**, **"Alpine 3.21.0"**.
* **Arch has no VERSION_ID**, so the agent falls back to `("Linux", kernel)`: platform_release = "6.12.1-arch1-1".  Nothing on the server can recognize Arch by name (AGENT: fix the fallback to NAME alone or BUILD_ID=rolling).
* The package-catalog report uses a *different* spelling: `os_info["distribution"]` = the **unstripped** NAME ("Fedora Linux", "Rocky Linux", "Red Hat Enterprise Linux", "Debian GNU/Linux", "Amazon Linux", "Alpine Linux", "Arch Linux") (`sysmanage-agent/.../communication/data_collector_catalog.py:122-127`, `os_info_collection.py:706`).

The server has at least **ten independent substring tables** that turn these strings into a family, and they disagree.  The common misses:
`"rhel"` never matches "red hat enterprise"; `"Rocky Linux"` never matches "Rocky 9.5"; `"amazon linux"` / `"AmazonLinux"` never match "amazon 2023"; `"SUSE"` never matches "SLES"; nothing matches Arch; Alpine is often absent.
**Fix idea for the whole class (M):** one server-side `os_family(host)` resolver (reading `os_details` ID / ID_LIKE, which the agent already sends, before platform_release), returned on the host API so the frontend stops re-deriving it, and used by every builder below.  Plus a test that runs every builder against the real NAME strings listed above (today's tests use synthetic names, e.g. `tests/test_package_os_matching.py:54-58`).

## 1. Summary of gaps by platform

Approximate count of server (G) + engine (E) gaps from section 3 that hit each platform (a gap for "all Linux" or "all" counts for each).  AGENT-only items excluded.

| Platform | Gaps | Worst |
|---|---|---|
| Ubuntu | ~5 | UI ignores capabilities (G1); CA trust anchor dir wrong (E9); no Ubuntu STIG (E15) |
| Debian | ~8 | **vuln scan "not assessable" on every host (E1)**; package catalog rejected (G2); no release upgrade (G24); clone Ubuntu-only (G18) |
| RHEL (Red Hat proper) | ~20 | catalog rejected (G2); CVE rows likely never match (E2); firewall -> ufw (G5/E7); ClamAV Debian layout + no AV default (G3/G4/E8); Ansible unsupported (G9); lifecycle unknown (E6); upgrade via Fedora method (E20); provisioning installs nothing (E11); repos tab hidden (G11) |
| Rocky / Alma / Oracle | ~15 | catalog rejected (Rocky, Oracle: G2); **Oracle vuln not assessable (E1)**; CVE match (E2); lifecycle unknown/no data (E6); repos tab hidden (G11); Oracle firewall/Ansible/provisioning (E7/G9/E11) |
| Fedora | ~8 | catalog rejected (G2); ClamAV installs non-existent epel-release (G3/E8); vuln not assessable (E19) |
| Amazon Linux 2023 | ~22 | catalog rejected (G2); **advisory false positives (E4)**; AV epel + no default (G3/G4); Ansible unsupported (G9); no lifecycle data (E6); no feeds (E18/E19); provisioning installs nothing (E11); FIPS missing (E16); no mirror catalog (G16) |
| openSUSE (Leap/TW) | ~10 | firewall -> ufw (G5/E7); OTEL apt plan (G7); air-gap repoint file ignored (E10); Tumbleweed no advisory feed (E5); vuln not assessable (E19) |
| SLES | ~14 | **no SUSE advisories (E5)**; firewall -> ufw (G5/E7); lifecycle no data (E6); FIPS wrong method (E16); repos tab hidden (G11); air-gap repoint ignored (E10) |
| Alpine | ~22 | catalog rejected (G2); ClamAV Debian/systemd layout + no AV default (G3/G4); firewall -> ufw (G5); OTEL apt plan (G7); default mirror never applied (G15); air-gap repoint ignored (E10); no lifecycle data, vuln not assessable (E6/E19); no answer file (E21) |
| Arch | ~18 | unrecognizable by name (sec 0, AGENT); catalog rejected (G2); no advisory/CVE feed (E18/E19); Ansible unsupported (G9); no mirroring/air-gap (G16/G17); agent_install `yay` as root (E21) |
| FreeBSD | ~9 | firewall roles silently no-op (G6); lifecycle unknown (E6); scripts bash/zsh path (G13); virtualization status fallback (G21); clone/transfer Linux-only (G18) |
| OpenBSD | ~16 | **errata/syspatch path never runs (E3)**, errata feed off by default (G20); firewall roles no-op (G6); OTEL refused (G8); scripts path (G13); no mirror (G16); air-gap raises (E10); no lifecycle data (E6); no upgrade method (E20) |
| NetBSD | ~19 | no advisory family/feed (E3/E18); firewall roles no-op (G6); OTEL refused (G8); no hypervisor (G22); no mirror/air-gap (G16/G17); no lifecycle (E6); pkgin remediation falls back to apt (E17); OS upgrade listed but none exists (G24) |
| macOS | ~17 | **OTEL deploy and Graylog attach return a false "engine not loaded" 503 (G7/G8)**; firewall engine raises (E7); query packs wrong_platform (E13); scripts never match Macs (G14); lifecycle unknown (E6); no child hosts (G22); Homebrew/apps not assessed (E19) |
| Windows x64 / ARM64 | ~13 | **no backups (G19)**; no advisory feed (E18); lifecycle unknown (E6); WSL only, no Hyper-V (G22); Graylog only with sidecar (G8); package remediation has no winget (E17); OTEL via choco (E12) |
| snap agent | AGENT | server and engines cannot tell a confined agent; everything rests on the capability report (G1, E29) |
| Flatpak agent | AGENT | same; self-update impossible (ROADMAP) yet Update Agent is offered unless the agent drops `update_agent` from `commands` |

## 2. Feature x platform matrix

W = works (server/engine side; may still need the agent), NA = does not apply (reason in sec 4), GAP = sec 3, AGENT = server is platform-neutral and the outcome rests on the agent's handler/collector, ? = not determinable from the code read.
Columns: Ubu, Deb, RHEL (Red Hat proper), R/A/O (Rocky/Alma/Oracle), Fed, AL23, oSUSE, SLES, Alp, Arch, FBSD, OBSD, NBSD, mac, Win (x64+ARM64 behave the same on the server).

| Feature (server command / path) | Ubu | Deb | RHEL | R/A/O | Fed | AL23 | oSUSE | SLES | Alp | Arch | FBSD | OBSD | NBSD | mac | Win |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| UI gating by capabilities (G1) | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |
| Available-package catalog ingest (G2) | W | GAP | GAP | GAP(R,O) W(A) | GAP | GAP | W | W | GAP | GAP | W | W | W | W | W |
| Package install / uninstall (`install_packages`) | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT |
| Updates check / apply (`apply_updates`) | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT |
| OS release upgrade (G24) | W | GAP | GAP | GAP | W | NA | W | GAP | GAP | NA | W | W | GAP | W | W |
| Third-party repos (G11, G12) | W | W | GAP | GAP | W | GAP | W | GAP | GAP | GAP | GAP(UI) | NA | GAP(UI) | GAP(UI) | GAP(UI) |
| Default repos / enabled package managers (G12) | W | W | GAP | GAP(Rocky) | W | GAP | W | W | GAP | GAP | W | W | W | W | W |
| ClamAV deploy plan (G3) | W | W | GAP | W | GAP | GAP | W | W | GAP | W* | W | W | W | W | W |
| AV auto-deploy / OS default (G4) | W | W | GAP | GAP(UI Rocky) | W | GAP | W | W | GAP | W* | W | W | W | W | W |
| Swap for ClamAV floor | W | W | W | W | W | W | W | W | W | W | W | W | W | NA | NA |
| Malware scan / quarantine | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT |
| Firewall enable/disable (G5; engine E7) | W | W | GAP | W(OSS) GAP(engine A,O) | W | W(OSS) GAP(engine) | GAP | GAP | GAP | GAP | W | W | W | W(OSS) GAP(engine raises) | W |
| Firewall roles / ports (G6) | W | W | GAP | W | W | W | GAP | GAP | ? | ? | GAP | GAP | GAP | NA | W |
| Firewall remove (fe) | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |
| Config mgmt Ansible prereq (G9) | W | W | GAP | W(R,A) GAP(O) | W | GAP | W | W | W | GAP | W | W | W | W | W |
| OpenTelemetry deploy (G7, G8) | W | W | W | W | W | W | GAP | GAP | GAP | GAP | W | GAP | GAP | GAP | W |
| Graylog attach (G8) | W | W | W | W | W | W | W | W | ?(OpenRC) | W | W | W | W | GAP | GAP(non-sidecar) |
| Scripts (`execute_script`) (G13, G14) | W | W | W | W | W | W | W | W | GAP(bash) | W | GAP | GAP | GAP | GAP | W |
| Remote terminal | not built (Phase 37) | | | | | | | | | | | | | | |
| Child hosts / virtualization (G21, G22) | W | W | W | W | W | W | W | W | W | W | W | W | GAP | GAP | W (WSL only) |
| Child agent update (G23) | W (LXD) | | | | | | | | | | GAP (bhyve) | GAP (vmm) | | | W (WSL) |
| Backups (restate) | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | GAP (G19) |
| Backup restore-to-other-host (transfer) (G18) | W | W | W | W | W | W | W | W | W | W | GAP | GAP | GAP | GAP | NA |
| Clone to VM / restore drill (G18) | W | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |
| Vulnerability (CVE) matching (G20, E1, E2, E19) | W | GAP(E1) | GAP?(E2) | GAP(E1 Oracle, E2) | GAP | GAP | GAP | GAP | GAP | GAP | W | W(base) GAP(ports) | W | W(OS) GAP(apps) | W(OS) GAP(apps) |
| Advisory / errata matching (G20, E3-E5, E18) | W | W | W | W(RHSA approx) | W | GAP(E4 false pos.) | W(Leap) GAP(TW) | GAP(E5) | W | GAP | W | GAP(E3) | GAP | GAP | GAP |
| OS lifecycle / EOL (E6) | W | W | GAP | GAP | W | GAP | W(Leap) NA(TW) | GAP | GAP | NA | GAP | GAP | GAP | GAP | GAP |
| Compliance benchmarks (E15) | W(CIS) GAP(STIG) | GAP | W(STIG 8) GAP(9/10) | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W(baseline; CIS NA) | W(baseline) | W(baseline) | W | W |
| Repository mirroring default re-point (G15, G16) | W | W | W | W | W | GAP | W | W | GAP | GAP | W | GAP | GAP | NA | NA |
| Air-gap re-point / tools repo (G17) | W | W | W | W | W | ? | W | W | W | GAP | W | GAP | GAP | GAP | GAP |
| Provisioning (E11, E21) | W | W | GAP | W(R,A) GAP(O) | W | NA(cloud image only) / GAP(recipe) | W | W | GAP | GAP | W | GAP | NA | NA | GAP |
| Package cleanup / kernel hygiene | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | GAP(UI) | AGENT | GAP(UI) | GAP(UI) | GAP(UI) | GAP(UI) | GAP(UI) |
| Smartmontools / hardware health | W | W | W | W | W | W | W | W | W | W | W | AGENT | AGENT | AGENT | AGENT |
| Time sync status / resync | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT |
| Metrics, certificates, asset tags, users/groups, hostname, reboot/shutdown, processes, services, diagnostics, compliance evidence | AGENT (server platform-neutral; enqueue gate only) | | | | | | | | | | | | | | |
| Agent update (`update_agent`) | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT | AGENT |
| Ubuntu Pro | W | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA |
| CA trust / SSH key deploy (secrets, E9) | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |
| Query packs (E13) | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP | W |
| Snap proxy | W | ?(snapd) | ?(snapd) | ?(snapd) | ?(snapd) | NA | ?(snapd) | NA | NA | ?(AUR) | NA | NA | NA | NA | NA |
| FIPS (E16) | W(Pro) | NA | W(8/9) GAP(10) | W | W | GAP | NA | GAP | NA | NA | NA | NA | NA | NA | ? |
| Image mode | AGENT (bootc/OSTree hosts only) | | | | | | | | | | | | | | |
| Fleet jobs (run_script) (G13) | as Scripts | | | | | | | | | | | | | | |

`W*` Arch: works only by accident -- the kernel string "6.12.1-arch1-1" contains "arch", which the AV table matches (`be/services/av_plan_builder.py:100`), and Arch resolves to the seeded "Linux" AV default.

## 3. GAPs (numbered)

### Cross-cutting

**G1. The UI does not use the agent's capability report to disable anything.**  The server stores the report (`be/persistence/models/core.py:303-327`, ingest `be/services/agent_capability_service.py:205-241`) and refuses at enqueue any command the agent does not list (`be/websocket/queue_operations.py:173-188`, 409 handler `be/startup/exception_handlers.py:67`).  The frontend reads it only for the read-only card (`fe/Components/HostDetail/HostCapabilitiesCard.tsx`, `fe/Components/HostDetail/HostInfoTab.tsx:829-832`) and the "limited" column (`fe/Components/hostsColumns.tsx:264`); no button, menu or tab consults `commands` / `unavailable` / `not_applicable`.  The Pro+ plugin-src does not either.  Several handlers then throw the 409 detail away (`fe/Components/HostDetail/useHostLifecycle.ts:244,271,296,315`; `fe/Pages/Updates.tsx:534`, `fe/Pages/OSUpgrades.tsx:171` log to console only).  So "Update agent" on a host whose agent cannot update still shows a generic failure.
Two structural limits behind it: (a) the gate is per COMMAND, so it only refuses what the agent suppresses (`sysmanage-agent/.../core/capability_probes.py` suppresses virtualization, Ubuntu Pro, backup, cleanup... but not `update_agent`, repositories, `os_release_upgrade` per platform -- AGENT); (b) every plan-based feature (firewall, AV, OTEL, Graylog, smartmontools, Ansible install, mirror re-point, SSH-key/cert deploy) rides `apply_deployment_plan`, which every agent advertises, so capabilities cannot say "no firewall here" -- the per-OS refusal must come from the plan builder.
Fix: a `useHostCapability(host, command) -> {allowed, reason}` hook (unknown = allowed, matching `host_supports`), applied to every host action, disabled-with-tooltip instead of hidden; a shared `apiErrorText` that shows the server `detail`; plan builders raise a typed "unsupported on <os>" that the API returns as 409 with a reason.  **M** (hook) + **M-L** (apply everywhere).

**G2. Available-package catalog is rejected (`os_mismatch`) on Debian, Fedora, RHEL, Rocky, Oracle, Amazon, Alpine, Arch.**  `be/api/package_handlers.py:76-111` calls `host_matches_os(host, os_name, os_version)` (`be/api/package_host_selector.py:28-38, 58-86`).  The agent sends the unstripped NAME ("Fedora Linux", "Debian GNU/Linux", "Rocky Linux", "Red Hat Enterprise Linux", "Oracle Linux Server", "Amazon Linux", "Alpine Linux", "Arch Linux"); `LINUX_DISTROS` holds only Ubuntu, CentOS Stream, Fedora, RHEL, Rocky, AlmaLinux, openSUSE Leap/Tumbleweed, SLES, so these fall to the generic branch `platform == os_name` ("Linux" != "Fedora Linux") and the batch is refused.  Deltas need a baseline, so they fail too (`be/api/package_handlers.py:502-560`).  Effect: the Packages page search / "install on every host of this OS" (`find_hosts_for_os`, same file `:89-145`) has nothing for those OSes, and the agent keeps re-offering the catalog (its own re-ship guard limits the traffic).  Same table duplicated in `be/api/packages_helpers.py:108-131` (`_parse_host_os`).  The tests pass only synthetic names (`tests/test_package_os_matching.py:54-58`).  Fix: normalize both sides through the sec-0 resolver (strip " Linux", map "Debian GNU/Linux" -> Debian, "Red Hat Enterprise" -> RHEL, accept platform_release.startswith(stripped NAME)); add real NAME strings to the test.  Confirm on a live Debian/Fedora host log ("attempted to report packages for").  **S**

**G3. ClamAV deploy plan picks the wrong layout or uninstallable packages.**  `be/services/av_plan_builder.py:70-115`:
- RHEL proper: "red hat enterprise 9.4" contains none of `rhel, centos, rocky, alma, oracle, fedora, amazon` (`:83`), so it falls to the Debian default (`clamav-daemon`, `/etc/clamav`), wrong on RHEL.
- Fedora and Amazon Linux 2023: the RPM branch installs `epel-release` (`:86`), which does not exist on Fedora or AL2023 (AL2023 has no EPEL); RHEL proper ships no `epel-release` in its own repos either.  Whether one missing package fails the whole install is AGENT (plan executor), but dnf refuses unknown names by default.
- Alpine: falls to the Debian default (systemd unit names `clamav-daemon`/`clamav-freshclam`, `/etc/clamav/clamd.conf`); Alpine uses OpenRC `clamd`/`freshclam` and `/etc/clamav/` with different package names (`clamav`, `clamav-daemon`, `freshclam`).
- Arch: works only via the kernel string (sec 0).
Fix: family from the resolver; RPM branch adds `epel-release` only on EL clones (Rocky/Alma/Oracle use `oracle-epel-release-el9` on Oracle), RHEL via the EPEL URL or `subscription-manager repos --enable codeready-builder`, nothing on Fedora/AL2023; an Alpine/OpenRC branch.  **S-M**

**G4. Antivirus OS default not found -> auto-deploy skips the host ("security on by default" broken) and the UI disables Deploy.**  `be/services/av_auto_deploy.py:103-115` takes the first word of the release: RHEL -> "Red", Amazon -> "Amazon", Alpine -> "Alpine".  Seeded defaults are Ubuntu, CentOS, Rocky, AlmaLinux, Oracle, **AmazonLinux**, openSUSE, SLES, Arch, Manjaro, FreeBSD, OpenBSD, NetBSD, macOS, Darwin, Windows, Linux, Fedora, Debian (`alembic/versions/4b3a68c8beee_seed_remaining_antivirus_defaults.py:42-57`, `h7i8j9k0l1m2_add_linux_antivirus_default.py:27`, `s8t9u0v1w2x3_add_debian_antivirus_default.py:56`) -- no "Red", "Amazon", "Alpine".  `reconcile` then tallies `no_default` and never deploys (`:388-389`).  Same lookup feeds the host page (`be/api/antivirus_status.py:230`) and the frontend mirror `fe/Components/HostDetail/hostDetailHelpers.ts:267-282`; the settings page keys are yet another spelling ("RHEL", "Rocky Linux": `fe/Components/AntivirusDefaultsSettings.tsx:42-62`), so even after an admin sets "RHEL" or "Rocky Linux" the host never matches.  Fix: key defaults by resolver family, seed RHEL/Amazon/Alpine (and keep aliases), one resolver server-side, returned to the UI.  **S-M**

**G5. Firewall flavor wrong on RHEL proper, openSUSE, SLES, Alpine, Arch.**  `be/services/firewall_plan_builder.py:57-65`: Linux defaults to `ufw` unless the release contains ubuntu/debian (ufw) or `rhel, centos, fedora, rocky, alma, oracle, amazon` (firewalld).  "Red Hat Enterprise" misses -> ufw (RHEL ships firewalld).  openSUSE Leap 15+/SLES 15+ use firewalld -> get ufw.  Alpine (awall/nftables) and Arch (no default; nftables/ufw both optional) get ufw silently.  Used by enable/disable/restart/deploy (`be/api/firewall_status.py:187,236,284,332`), roles (`be/api/firewall_roles_helpers.py:295,365`), posture remedies (`be/services/posture_remedies.py:232-241`) and provisioning (`be/services/provisioning_result_handlers.py:95`).  Fix: suse/sles -> firewalld; red hat -> firewalld; Alpine -> nftables/awall plan or an explicit refusal; Arch -> detect installed (firewalld/ufw/nftables) from the package inventory.  **S** (+M for an nftables flavor)

**G6. Firewall roles (port permits) silently do nothing on FreeBSD, OpenBSD, NetBSD (and macOS), even with Pro+ licensed.**  `be/services/firewall_plan_builder.py:747-758` (pf) and `:824-...` (npf) return an empty plan with a note "use the Pro+ firewall_orchestration_engine"; macOS `:662-676` likewise.  But `queue_apply_firewall_roles` always uses this OSS builder (`be/api/firewall_roles_helpers.py:283-316`) and never consults the engine, so assigning a role to a BSD host queues an empty plan and reports success.  Fix: route pf/npf (and macOS pf anchors) through the engine when licensed, otherwise refuse with the reason shown in the UI.  **M**

**G7. OpenTelemetry deploy is broken on macOS and gets the wrong (apt) plan on openSUSE/SLES, Alpine, Arch.**  `be/services/observability_shim.py:48-54` maps `"darwin" -> "macos"`, but hosts report "macOS" -> lowercased "macos" is not a key, `plat != "linux"` -> `None` (`:89-97`), and the endpoint returns 503 "requires the Pro+ observability_engine" (`be/api/opentelemetry/deployment.py:145-153`) -- a false message on a licensed server.  On Linux the token is only `linux_apt` or `linux_dnf` (`:103-143`); zypper/apk/pacman hosts fall to `linux_apt` and run `apt-get` (the docstring admits it).  The same detection feeds remove/service-control/grafana connection (`:332, :382, :432`).  Also the keyword `amazon linux` (`:171`) misses "amazon 2023" (rescued only by the dnf package-inventory signal).  Fix: add "macos" key; add `linux_zypper`, `linux_apk`, `linux_pacman` tokens (engine work: see engine section) or refuse with a reason.  **S** (macOS) / **M** (new families)

**G8. Graylog attach and OTEL eligibility refuse platforms inconsistently.**  `be/services/observability_shim.py:237-316`: macOS returns None -> 503 "requires the Pro+ observability_engine" (`be/api/host_graylog.py:171-178`), again misleading; Windows works only with `windows_sidecar`.  OTEL eligibility excludes OpenBSD and NetBSD outright (`be/api/opentelemetry/eligibility.py:116-121`) while the shim maps both to engine tokens (`observability_shim.py:49-51`) -- one of the two is wrong.  Fix: macOS syslog/unified-log forwarding plan (or explicit "not supported on macOS: <reason>" 409); make eligibility come from the engine's `SUPPORTED_OTEL_PLATFORMS`.  **S-M**

**G9. Ansible prerequisite "unsupported" on RHEL proper, Oracle, Amazon, Arch.**  `be/services/config_mgmt_plan_builder.py:79-99` knows apt/zypper/apk/dnf from `ubuntu, debian, mint, pop, suse, sles, alpine, fedora, rhel, centos, rocky, alma`; "red hat enterprise", "oracle linux server", "amazon", Arch's kernel string -> "" -> no install plan (`:339-341`), so config management reports unsupported.  ansible-core is in RHEL/Oracle AppStream, AL2023 and Arch (`pacman -S ansible-core`).  Fix: add red hat/oracle/amazon to dnf; add a pacman family (`be/services/config_mgmt_engines.py` package map too).  **S**

**G10. Package-manager tables miss whole distros.**  `be/api/enabled_package_managers.py:39-76` and `be/api/default_repositories.py:212-234`: no Amazon Linux, Alpine (apk) or Arch (pacman); keys "RHEL" and "Rocky Linux" never match a host ("Red Hat Enterprise 9.4", "Rocky 9.5") because the lookup is `platform_release LIKE '<os_name>%'` (`be/api/default_repositories.py:115-122, 158-159`).  So default repositories / optional package managers never apply to RHEL, Rocky, Amazon, Alpine, Arch hosts.  Fix: resolver family keys; add apk, pacman, Amazon.  **S**

**G11. Third-party repositories tab hidden with no reason on RHEL, Rocky, Alma, Oracle, Amazon, SLES, Alpine, Arch; dialog broken on macOS, Windows, FreeBSD, NetBSD.**  `fe/Pages/HostDetail.tsx:80-105`: `platform` is always "Linux", so only the `platformRelease` lines count; 'RHEL'/'CentOS' never match "Red Hat Enterprise"/"Rocky"/"AlmaLinux"; 'SUSE' does not match "SLES".  The dialog takes `osName = platform_release || platform` (`fe/Components/HostDetail/HostDetailTabContent.tsx:525`), so macOS ("Sequoia 15.6"), Windows ("11"), FreeBSD/NetBSD (bare version) get no fields and no URL (`fe/Pages/ThirdPartyRepositories.tsx:343-352, 685-911`); `:491` compares `osName === 'Ubuntu'` (never equal to "Ubuntu 24.04").  Agent side: `repository_operations.py:23-25` families miss `ol`, `amzn`, `sles` ID values and have no apk/pacman/OpenBSD path (AGENT).  OpenBSD is NA (no third-party repository concept; PKG_PATH/installurl is the mirror, not a repo) but is hidden without saying so.  Fix: gate on the `repositories` capability group and show the not_applicable reason; dispatch the dialog on `platform` + family.  **M**

**G12. (merged into G10)**

**G13. Scripts / fleet run_script hard-code `/bin/<shell>` and Windows PowerShell.**  Server plan: `be/services/script_plan_builder.py:76-95`; the agent builds the same plan for `execute_script` (`sysmanage-agent/.../operations/script_operations.py:113-142`, AGENT).  `bash`/`zsh` live in `/usr/local/bin` on FreeBSD/OpenBSD and `/usr/pkg/bin` on NetBSD, and are absent by default on Alpine, yet the UI offers bash/zsh for freebsd/openbsd/netbsd (`fe/Components/scripts/scriptsHelpers.ts:24-29`).  `powershell` is offered for linux/darwin (`:28`) but the plan runs `powershell` (the Linux/macOS binary is `pwsh`) from `C:/Windows/Temp`.  Fix: resolve the interpreter by name via PATH (`/usr/bin/env bash`) or from the host's reported shells, and a pwsh branch for non-Windows.  **S**

**G14. Scripts never match Macs.**  `fe/Components/scripts/scriptsHelpers.ts:51-63` `normalizePlatform('macOS')` returns `'linux'` (only `'darwin'` maps), so darwin scripts are never offered to current Macs and Linux scripts are; incompatible hosts silently vanish from the execute list (`fe/Pages/Scripts.tsx:159-166`).  **S**

**G15. Alpine default mirror is assignable but never applied.**  Alpine known versions are seeded (`alembic/shared/versions/s19alpinemirror_add_alpine_known_versions.py:40-44`) and `apk` is a valid platform (`be/api/repository_mirroring_setup.py:159`), but `_APPLY_BUILDERS` / `_REVERT_BUILDERS` have no `apk` entry (`be/api/repository_mirroring.py:747-771`), so `_plan_for` returns None (`:780-787`) and hosts are never re-pointed -- silently.  The engine already has `build_apk_mirror_sync_plan` (`be/api/repository_mirroring.py:258`).  Fix: add apk apply/revert builders (engine) + dispatch entries.  **S-M**

**G16. Mirroring covers apt/dnf/zypper/FreeBSD pkg/apk only; the known-version catalog is stale and x86_64-only.**  No pacman (Arch), OpenBSD (`installurl`), NetBSD (pkgin `repositories.conf`) mirroring at all (`be/api/repository_mirroring_setup.py:159`).  Catalog rows (`alembic/shared/versions/s1shared_create_mirror_known_version.py`) stop at Debian 12, Fedora 41, Leap 15.6, SLES 15 SP6, EL9, FreeBSD 14; nothing for EL10 (RHEL/Rocky/Alma/Oracle 10), Debian 13, Fedora 42/43, Leap 16, Amazon Linux 2023, CentOS Stream, FreeBSD 15; upstream URLs are amd64/x86_64 only, so an aarch64 host would be pointed at the wrong architecture.  Fix: data rows (S each) + `$basearch` URLs; pacman/OpenBSD/NetBSD mirroring is engine work (L).  macOS/Windows: NA (Homebrew bottles / winget are vendor CDNs with no supported local mirror format -- weaker NA; say so in docs).

**G17. Air-gap re-point and tools repositories: apt, dnf, zypper, apk, FreeBSD pkg only.**  `be/services/airgap_repoint_service.py:58-62, 360-371`; `be/services/airgap_tools.py:82-94`.  Arch, OpenBSD, NetBSD, macOS and Windows hosts on an air-gapped appliance get no package source and no SysManage tools repository; `_DNF_DISTROS` also lacks oracle/amazon (a repo whose distro is "oracle" works only via the os_details fallback `:376-383`).  Fix: OpenBSD/NetBSD (pkg_add / pkgin over a local tree) M each; Windows/macOS L or documented NA for the air-gap appliance.  **M-L**

**G18. Backup restore-onto-another-host is Linux-only; clone-to-VM and restore drills are Ubuntu x86_64-only.**  Transfer: `be/services/backup_transfer.py:94-103` requires `platform == linux` and the same first word of the release (so "Red"/"Rocky" etc work, BSD/macOS never).  Clone: facts `ubuntu` / `x86_64` (`be/services/backup_clone.py:177-184, 215-216`) and the Ubuntu ISO (`:60, :89-93`); the engine's `clone_refusal` decides on them; drills inherit it (`be/services/backup_drill_net.py`).  restore "full" coverage defaults to Ubuntu/Debian unless restate reports `reinstall` (`be/services/backup_views.py:59-61, 120-138`) -- that part is restate-driven, fine.  Fix: transfer for FreeBSD/OpenBSD/NetBSD/macOS same-OS (M); clone for Debian (preseed) and EL (kickstart) next (L each); arm64 (M).

**G19. No backups for Windows hosts.**  restate never runs on Windows (`be/services/backup_server_paths.py:82-84`, `be/services/backup_views.py:58-61`); the capability report marks it not applicable.  Not acceptable as "does not apply" -- Windows has files and a package list worth backing up.  Fix: restate Windows driver (restate repo; via the restate session) or VSS + an alternative engine.  **L**

**G20. Vulnerability / advisory / lifecycle data sources missing for supported OSes (OSS registries; engine details in the engine section).**
- CVE sources (`be/vulnerability/cve_sources.py:18-71`): NVD, Ubuntu, Debian, Red Hat, MSRC, FreeBSD VuXML, NetBSD pkg-vulnerabilities, macOS (NVD).  No SUSE OVAL/CSAF, Alpine secdb, Amazon ALAS, Oracle ELSA, Arch ASA, OpenBSD (errata only via advisories), Rocky/Alma (RLSA/ALSA; RH data is approximate for clones).  macOS: Homebrew formulas/apps not assessed (ROADMAP-known); Windows third-party apps the same question.
- Advisory sources (`be/advisory/advisory_sources.py:13-82`): Ubuntu, Red Hat, SUSE, Debian, Fedora, Alpine, FreeBSD, OpenBSD (**disabled by default**, `:79`).  No Amazon ALAS, Oracle ELSA, Rocky RLSA, Alma ALSA, Arch ASA, NetBSD, macOS, Windows (MSRC).  OpenBSD off by default contradicts "security on by default".
- Lifecycle products (`be/os_lifecycle/os_lifecycle_sources.py:27-41`): ubuntu, debian, fedora, rhel, centos, almalinux, rocky-linux, opensuse, sles, freebsd, macos, windows.  Missing slugs endoflife.date already publishes: `amazon-linux`, `oracle-linux`, `alpine-linux`, `openbsd`, `netbsd`; and the map keys ("rocky", "redhat") must match what the engine normalizes a host to (see engine section).  Arch: NA (rolling).
Fix: add registry entries (S each) + engine fetch/parse (M each).

**G21. Virtualization status has no FreeBSD fallback.**  `be/api/child_host_virtualization_status.py:162-180` infers Windows/Linux/OpenBSD when no stored report exists; FreeBSD falls to "Unknown platform" (empty types) until the agent reports.  Also `_validate_platform_for_child_type` checks only wsl and kvm (`be/api/child_host_virtualization.py:169-182`): an lxd/vmm/bhyve create on the wrong OS is not refused server-side.  **S**

**G22. No hypervisor support on macOS or NetBSD, and Windows is WSL-only.**  Supported types: WSL (Windows), LXD+KVM (Linux), vmm (OpenBSD), bhyve (FreeBSD) (`be/api/child_host_virtualization_enable.py:147-775`; `fe/Pages/HostDetail.tsx:111-119`).  NetBSD has NVMM (+qemu); macOS has Virtualization.framework (tart/UTM); Windows has Hyper-V (`hyperv` is even named in `be/persistence/models/child_host.py:59`).  The tab is hidden on macOS/NetBSD with no reason; `fe/Components/HostDetail/hostDetailHelpers.ts:294-296` disagrees with HostDetail (omits the BSDs, so `useHostData.ts:176` never loads their child hosts) and HostDetail requires `container_engine` even for KVM/vmm/bhyve (`HostDetail.tsx:113`).  Fix: one predicate driven by the `virtualization`/`child_hosts` groups; Hyper-V (L), NVMM (L), macOS (L) or documented as not yet built.

**G23. "Update child agent" works only for LXD and WSL children.**  `be/api/child_host_control.py:150-166` returns False for kvm/bhyve/vmm -> `raise_engine_declined()` (`:504-505`), a 502.  The docstring says to use the linked host's own Update Agent instead -- then the UI should not offer it there (frontend: check `HostChildHostsTab` actions).  **S**

**G24. OS release upgrade: only Ubuntu, Fedora, openSUSE, macOS, Windows, OpenBSD, FreeBSD.**  Server list `be/api/updates/constants.py:7-17` includes `netbsd-upgrade`, which no agent emits; the agent emits ubuntu-release, fedora-release, opensuse-release, macos-upgrade, windows-upgrade, openbsd-upgrade, freebsd-upgrade (AGENT).  Missing: Debian (codename bump), RHEL/Rocky/Alma/Oracle (leapp / ELevate), SLES (`SUSEConnect`/`zypper migration`), Alpine (branch bump), NetBSD (sysupgrade).  Amazon (no in-place major) and Arch (rolling) are NA.  The UI filter labels `ubuntu-release` as "Ubuntu/Debian" (`fe/Pages/OSUpgrades.tsx:305-312`).  **L** overall (AGENT + server labels S).

**G25. Package cleanup card shown only when `platform === 'Linux'`.**  `fe/Components/HostDetail/HostSoftwareTab.tsx:78`; the agent has cleanup backends for FreeBSD, NetBSD, OpenBSD, macOS (brew) and Windows' component store (`sysmanage-agent/.../operations/package_cleanup_backends.py:361-380`); the card even handles the Windows store (`HostCleanupCard.tsx:41`), and Alpine sees it but is `wrong_platform`.  Fix: gate on the `package_cleanup` command.  **S**

**G26. Frontend string-matching mirrors of the same bugs** (from the frontend pass): repository-mirroring host picker regex misses "amazon 2023" and "almalinux" (`fe/Components/repositoryMirroring/helpers.ts:31-36`); Add User shells use `/usr/local/bin` on NetBSD and `/bin/bash` on Alpine, and GID >= 1000 is enforced on macOS (501+) (`fe/Components/HostDetail/AddHostAccountModal.tsx:86,239-251`, `AddHostGroupModal.tsx:76`); script shebangs `/usr/local/bin/*` on NetBSD (`fe/Components/scripts/scriptsHelpers.ts:172-205`); Settings COPR/OBS fields keyed on RHEL/CentOS/SUSE (`fe/Components/RepositoryOSFields.tsx:99,119,260`, `HostDefaultsSettings.tsx:328-332`); firewall "Remove" offered though the handler always errors "not yet supported" (FirewallStatusCard `:417, :621-627`); OTEL deploy on the Info tab ignores eligibility (`fe/Components/HostDetail/HostInfoTab.tsx:238-258`); package-manager / OS-upgrade filter lists hard-coded and incomplete (`fe/Pages/Updates.tsx:805-818`, `OSUpgrades.tsx:305-312`); image-mode hosts still get Add/Uninstall package (`HostSoftwareTab.tsx:97,254`); bulk reboot ignores `reboot_unsafe` (`fe/Pages/Hosts.tsx:228`); bulk OTEL uses `Promise.all` so one refusal reports the whole batch failed (`Hosts.tsx:404-425`).  **S** each.

### Pro+ engines (`pp/`)

Spot-verified by hand: E1, E3, E6 and the missing `Host.os_name` column (`be/persistence/models/core.py` has `platform_version` and `os_details` but no `os_name`/`os_version`), which several engines read first.  Several engine test suites build hosts no agent produces (`os_name=` on Host; "Debian" instead of "Debian GNU/Linux", e.g. `pp/vuln_engine/test_vuln_engine.py:616`), which is why these pass CI.

**E1. Vulnerability scanning: every real Debian and Oracle Linux host is "not assessable".**  `pp/vuln_engine/vulnerability_service.pxi:81-106` `_host_os_label` takes `os_details.distribution` = os-release NAME ("debian gnu/linux", "oracle linux server") and requires an EXACT member of `_FEED_FAMILIES` (`:20-42`: "debian", "oracle linux").  Fix: match on os-release ID / ID_LIKE, or prefix.  **S**

**E2. Red Hat CVE rows probably never match an installed package (RHEL/Rocky/Alma/CentOS/Oracle may scan "clean").**  `pp/vuln_engine/cve_fetchers.pxi:509-535` stores each hydra `affected_packages` entry (an NVR like `openssl-1:3.0.7-27.el9`) as the package name with no fixed version or release split.  Verify on a live EL host.  Fix: split NVR, keep fixed EVR per major, or reuse advisory_engine's OVAL/CSAF.  **M**

**E3. Advisory OS detection ignores `host.platform`: OpenBSD errata (syspatch) path never runs; OpenBSD/NetBSD get no family.**  `pp/advisory_engine/advisory_releases.pxi:78-99` reads `os_name` (no such column) then `platform_release` ("7.6") + `platform_version` (no OS name on OpenBSD/NetBSD).  The syspatch branch (`pp/advisory_engine/advisory_engine.pyx:321`) is unreachable for real hosts.  Fix: check `platform` first.  **S**

**E4. Amazon Linux 2023 gets false-positive advisories.**  Unknown release matches every advisory and rpm == dnf in `_managers_agree` (`pp/advisory_engine/advisory_releases.pxi:127-128`), so AL2023 is judged against RHEL/Fedora/SUSE errata.  Fix: an amazon family; never lenient across families.  **S**

**E5. SLES gets no SUSE advisories (and SLES 15.6 gets Leap's); Tumbleweed has no feed.**  Feed stored "suse:15" vs host "suse:15.6" (`pp/advisory_engine/advisory_feeds_distros.pxi:485-497`, `_MAJOR_ONLY` `advisory_releases.pxi:26`).  Fix: separate sles/leap families, SLES major-only, add Tumbleweed OVAL.  **S**

**E6. OS lifecycle "unknown" on RHEL, Rocky, Alma, FreeBSD, macOS, Windows; no data for Oracle, Amazon, SLES, Alpine, macOS, Windows, CentOS Stream, OpenBSD, NetBSD.**  `pp/lifecycle_engine/lifecycle_engine.pyx:146-173` reads `platform_release` before `platform` (so "14.2-RELEASE", "Sequoia 15.6", "11" match no alias) and needs an exact cycle ("9.4" vs endoflife's "9", `:322-329`); products loaded `:275-278` are only ubuntu, debian, fedora, rhel, almalinux, rocky-linux, opensuse, freebsd (the OSS registry `be/os_lifecycle/os_lifecycle_sources.py:27-41` lists more but they are not fetched).  Fix: platform first, major fallback, add slugs (`oracle-linux`, `amazon-linux`, `sles`, `alpine-linux`, `macos`, `windows`, `windows-server`, `centos-stream`, `openbsd`; NetBSD from its own release page).  **S**

**E7. Firewall orchestration engine: macOS raises; RHEL proper, Alma, Oracle, SUSE, Amazon, Alpine, Arch fall through to ufw; no nftables builder.**  `pp/firewall_orchestration_engine/firewall_orchestration_engine.pyx:202-221` (`plat == "darwin"` only; Linux needles rhel/centos/fedora/rocky).  Same class as G5.  **S** (+**M** nftables)

**E8. AV management engine has the OSS G3 bugs** (`pp/av_management_engine/av_management_engine.pyx:265-300`): "rhel" not "red hat"; no Alpine; `epel-release` on Fedora/AL2023.  **S**

**E9. Secrets engine CA-trust and SSH-key deploy assume Debian paths everywhere.**  `pp/secrets_engine/secrets_service.pxi:122-155, 217` reads `os_details["id"]`, which the agent never sends, so every host gets `/etc/ssl/certs` + `update-ca-certificates` -- fails on RHEL family (`update-ca-trust`, `/etc/pki/ca-trust/source/anchors`), SUSE (`/etc/pki/trust/anchors`), Arch (`trust anchor`), Alpine, BSDs, macOS (`security add-trusted-cert`), Windows (`certutil`), and even on Debian the anchor belongs in `/usr/local/share/ca-certificates`.  SSH keys assume `/home/<user>` (wrong on macOS `/Users`, Windows, OpenBSD root).  Fix: per-OS anchor/command table keyed by the resolver; home dir from the user inventory.  **M**

**E10. Air-gap repository engine writes repoint files zypper/apk ignore; oracle/openbsd pass validation then raise.**  `pp/airgap_repository_engine/airgap_repository_engine.pyx:364-395` (openSUSE/SLES -> `/etc/yum.repos.d`; Alpine `/etc/apk/repositories.d/sysmanage-airgap` without `.list`); `pp/airgap_repository_engine/airgap_validation.pxi:74,79`.  Collector gaps: Amazon, Arch, NetBSD.  **S**

**E11. Provisioning: RHEL, Oracle, Amazon images get the Ubuntu PPA recipe and never install the agent.**  `pp/provisioning_engine/agent_install.pxi:459-494` `_normalize_distro_id` (identical copies in virtualization and container engines; canonical copy rule applies) misses "Red Hat Enterprise Linux", "Oracle Linux Server", "Amazon Linux"; `pp/provisioning_engine/seed.pxi:106-111` falls back to `add-apt-repository`.  Fix: aliases + refuse unknown.  **S**

**E12. OTEL platform spec: amd64-only deb URL, Intel-only macOS prefix, dnf with no repo.**  `pp/observability_engine/otel_platform_spec.pxi:39, 131`: `linux_amd64` only (aarch64 Linux breaks), macOS config under `/usr/local` (Apple silicon is `/opt/homebrew`), `linux_dnf` runs `dnf install otelcol-contrib` which no EL/Fedora repo ships; no zypper/apk/pacman targets (`:15-31`); Windows path uses choco (not installed by default).  **S** each

**E13. Query packs mark macOS hosts `wrong_platform`.**  `pp/query_pack_engine/query_pack_engine.pyx:324-330` compares a query's `platforms` ("darwin", "posix" in osquery packs) to `host.platform.lower()` ("macos"); "posix" packs match nothing.  The OSS caller passes `platform.lower()` (`be/services/query_pack_dispatch.py:59-60`).  Fix: alias table.  **S**

**E14. Automation engine: `"win" in plat` is true for "darwin"** (`pp/automation_engine/automation_store.pxi:258-268`), offering powershell/cmd to a Darwin host.  Latent (agents send "macOS").  **S**

**E15. Compliance benchmarks: STIG only RHEL 8 (applied to 9/10 as well); CIS Linux is Ubuntu 24.04 text for every distro.**  `pp/compliance_engine/rules_data.pxi:706-710`, `rules_linux.pxi:152`.  No RHEL 9/10, Ubuntu, SLES STIG; no distro-specific CIS for RHEL/SUSE/Debian/Amazon/Alpine/Arch.  Working: CIS Windows 11 + Server 2022 (`rules_windows.pxi:10-49`), CIS macOS (`rules_macos.pxi:172`), SysManage BSD baseline (`rules_bsd.pxi:19`; CIS/DISA publish nothing for BSD = NA).  `rule_applies` matches platform exactly (`checks.pxi:833`).  **L** (STIGs) / **M** (CIS variants)

**E16. FIPS mapping** (`pp/compliance_engine/package_profiles.pxi:404-436`): AL2023 missing (supports `fips-mode-setup`); SUSE mapped to `fips-mode-setup` (SLES 15 uses `fips=1` + the fips pattern); RHEL 10 removed `fips-mode-setup`.  Debian/Alpine/Arch/macOS/BSDs: NA (no OS FIPS switch; Ubuntu via Pro).  **S-M**

**E17. Package remediation falls back to apt for unknown managers; no pkgin (NetBSD), winget/choco (Windows).**  `pp/compliance_engine/package_profiles.pxi:314-337`.  **S**

**E18. Advisory feeds missing:** Amazon ALAS, Arch ASA, NetBSD, macOS/Homebrew, Windows/MSRC, Tumbleweed; Rocky/Alma/Oracle read RHSA (acceptable approximation, but Oracle UEK/ELSA-only fixes are missed).  Feeds present: `pp/advisory_engine/advisory_engine.pyx:55`.  **M** each (ALAS, ASA first).

**E19. Vulnerability coverage honestly "not assessable":** Fedora, Amazon, openSUSE/SLES, Alpine, Arch, OpenBSD ports, Homebrew, winget/registry apps (`pp/_shared/cve_source_registry.py:65-114`).  OSV covers Alpine, SUSE, Rocky/Alma; Fedora via Bodhi; Amazon via ALAS.  **M** each.  (ROADMAP 28.16 already lists the macOS/Windows applications question.)

**E20. Lifecycle upgrade methods wrong/missing** (`pp/lifecycle_engine/lifecycle_engine.pyx:175-186`): RHEL/Rocky/Alma mapped to `dnf-system-upgrade` (Fedora-only; they need leapp/ELevate; Oracle leapp too); nothing for Alpine, Amazon, OpenBSD (`sysupgrade`), NetBSD, macOS (`softwareupdate`), Windows feature updates.  **M**

**E21. Provisioning coverage:** answer files only Ubuntu (autoinstall), Debian (preseed), Fedora/RHEL/Rocky/Alma/CentOS (kickstart), Leap/SLES (AutoYaST), FreeBSD (bsdinstall, no cmdline boot path) (`pp/provisioning_engine/answerfile.pxi:28-39`, `boot.pxi:28-33`).  Missing: Oracle (key only, S), Alpine answerfile (M), OpenBSD `install.conf` autoinstall (M), Windows autounattend (reuse `pp/virtualization_engine/windows_unattend.pxi`, M), Arch archinstall (M).  Seed init has no OpenBSD/NetBSD entry (`pp/provisioning_engine/seed.pxi:64-69`, S).  agent_install: Arch `yay -S` and macOS `brew install` refuse to run as root (`agent_install.pxi:243-251`, S-M); no Oracle/Amazon recipe; no snap/Flatpak channel; FreeBSD/OpenBSD/NetBSD/Alpine still `legacy=True`.  Compute providers libvirt + Proxmox only (`providers.pxi:414`, `proxmox.pxi:329`; public cloud L).  NA: macOS (Apple allows only MDM/DEP), Amazon (cloud images only), NetBSD (sysinst has no unattended mode).

**E22. Virtualization guests:** KVM cannot create OpenBSD or NetBSD guests (no cloud-init path); Docker is a declared type with no plans (`pp/container_engine/container_service.pxi:98`).  Host-side hypervisor gaps are G22.  **M**

**E23. Clone-to-VM and bare-metal rebuild refuse anything but Ubuntu x86_64** (`pp/backup_ops_engine/backup_ops_engine.pyx:456-457`, `recovery.pxi:88-89`).  Coded reasons (good), but 14 platforms refused.  Same as G18.  **L**

**E24. Glacier off-site copy accepts only ZFS dataset names** (`pp/backup_engine/_backup_offsite.pxi:94-96`): btrfs storage hosts (Linux) cannot use it.  **M**

**E25. Graylog sidecar Linux/Windows only, no macOS path at all** (`pp/observability_engine/graylog_sidecar.pxi:55,164`).  Same as G8.  **S-M**

**E26. Pro+ plugin-src: no platform or capability gating, and no reason on failure.**  Firewall and AV cards show every action on every host and turn a 4xx into a generic error (`FirewallOrchestrationCard.tsx:77-84`; AV card same); `HostLifecycleCard.tsx:159` shows "unknown" with no reason; `AdvisoriesCard` cannot tell "no feed for this OS" from "0 advisories" (false clean).  `VulnerabilitiesCard.tsx:193-222` is the one card that renders a coverage-gap reason -- the model to copy.  **M**

**E27. Config management NTP on Alpine:** chrony path `/etc/chrony/chrony.conf` is used only when the unit is "chrony"; Alpine's unit is `chronyd` (`pp/config_management_engine/ntp_policy.pxi:79-84`) -- wrong unless the agent reports `config_path`.  **S**

**E28. Latent "Darwin" keys:** malware `DEFAULT_PATHS` keyed "Darwin" (`pp/malware_engine/malware_engine.pyx:114-124`), working only through the OSS `_PLATFORMS` map (`be/services/malware_scans.py:54`); fleet selectors compare `platform` literally.  **S**

**E29. Snap / Flatpak confinement is invisible to every engine and to the server.**  Plans that `sudo`, rewrite `/etc` or call ufw/firewalld fail under strict confinement with no explanation.  Fix: an agent capability property (`confined`) and per-plan refusal reasons.  **M** (AGENT + server)

## 4. NA (does not apply), with the reason

- **Ubuntu Pro** on everything but Ubuntu: a Canonical subscription for Ubuntu only.  Agent reports `not_applicable` (`capability_probes.py:139-142`); the tab is hidden (`fe/Pages/HostDetail.tsx:122-127, 305`) -- acceptable, though a one-line "Ubuntu only" would be better.
- **Swap file for the ClamAV memory floor** on macOS and Windows (`be/services/av_swap.py:51, 100-101`): both size virtual memory themselves (dynamic swapfiles / pagefile); the reason is shown.  Acceptable.
- **WSL / LXD / KVM / vmm / bhyve on the other OSes**: each hypervisor is OS-specific (`be/api/child_host_virtualization_enable.py:147, 210, 273, 400`); the agent marks them `wrong_platform` (`capability_probes.py:110-125`).  Acceptable per hypervisor -- but see G22 for OSes that get none.
- **OS release upgrade on Arch** (rolling release: every update is the upgrade) and **Amazon Linux 2023** (AWS supports no in-place major upgrade; minor versions arrive through `dnf --releasever`).
- **OS lifecycle on Arch** (rolling, no EOL dates).
- **Third-party repositories on OpenBSD** (packages come only from the release's own set; the mirror is `installurl`, not a repository) -- acceptable, but say so instead of hiding the tab (G11).
- **Snap proxy** on FreeBSD, OpenBSD, NetBSD, macOS, Windows, Alpine, SLES, Amazon: snapd does not exist / is unsupported there.
- **Backup restore-to-another-host on Windows**: follows from G19 (no Windows backups at all), not a real NA.
- **Notes-from-a-Mac cloud backup** only on macOS (`be/services/cloud_backup_kinds.py:177`): it reads the Notes app.
- **Firewall role ports on macOS** (`be/services/firewall_plan_builder.py:662-676`): the Application Firewall is per-application, not per-port.  Weak: macOS also ships pf; acceptable only if the docs say so.
- **Repository mirroring for macOS / Windows** (G16): Homebrew bottles and winget/choco are vendor CDNs without a supported local-mirror format.  Weak NA; document.
- **Clone to VM for Windows** (would need a Windows restate first; G19).

## 5. UI actions not gated by capabilities (offered on every platform)

Every one of these sends a command that the agent may not route on some platform; none reads `host.agent_capabilities`.  The server's enqueue gate refuses only what the agent removed from `commands`, and several handlers then hide the refusal text (G1).

| Action | Agent command | Where (frontend) | Platforms where it can fail |
|---|---|---|---|
| Reboot / Shutdown (host, bulk) | `reboot_system`, `shutdown_system` | `HostDetailHeader.tsx:126,136`; `HostsActionBar.tsx:189,200` | snap/Flatpak agents (AGENT) |
| Update agent (host, bulk) | `update_agent` | `HostDetailHeader.tsx:146`; `HostsActionBar.tsx:126` | Flatpak (sandbox), Arch AUR package (ROADMAP 28.16), any build whose handler refuses |
| Edit hostname | `change_hostname` | `HostDetailHeader.tsx:62` | AGENT |
| Request available packages | `collect_available_packages` | `HostDetailHeader.tsx:108-114` | catalog then rejected on Debian/RHEL/Fedora/... (G2) |
| Add / uninstall package | `install_packages`, `uninstall_packages` | `HostSoftwareTab.tsx:97,254` | image-mode hosts; snap/Flatpak |
| Apply updates | `apply_updates` | `Pages/Updates.tsx` (errors to console, `:534`) | AGENT |
| OS release upgrade | `os_release_upgrade` | `Pages/OSUpgrades.tsx` (errors to console, `:171`) | G24 platforms |
| Third-party repo add/delete/enable/disable | `add_third_party_repository`, `*_third_party_repositories` | `Pages/ThirdPartyRepositories.tsx` | Oracle, Amazon, SLES (agent family miss), macOS/Windows/BSD dialog (G11) |
| Add/delete user, group | `create_host_user`, `create_host_group`, `delete_host_user`, `delete_host_group` | `HostUserAccessTab.tsx:98,279` | AGENT; wrong shell paths (G26) |
| Service start/stop/restart | `service_control` | `HostServerRolesTab.tsx:197-221` | AGENT |
| Kill process | `kill_process` | `ProcessesPanel.tsx:195,243` | AGENT |
| Refresh certificates | `collect_certificates` | `HostCertificatesTab.tsx:293,303` | AGENT |
| Diagnostics (host, bulk) | `collect_diagnostics` | `HostDiagnosticsTab.tsx:88` (no `active` check either) | AGENT |
| Compliance scan | `collect_compliance_evidence` | `HostCompliancePanel.tsx:258,270` | AGENT / engine benchmark coverage |
| Request host data / broadcast refresh | `get_system_info` etc. | Hosts page | AGENT |
| Execute script | `execute_script` | `Pages/Scripts.tsx` (platform filter buggy, G14) | BSD bash/zsh, Linux/macOS PowerShell (G13) |
| Firewall deploy/enable/disable/restart/roles/remove | `apply_deployment_plan` | `FirewallStatusCard.tsx:603-691` | G5, G6; Remove always fails |
| Antivirus deploy/enable/disable/remove (host, bulk) | `apply_deployment_plan` | `AntivirusStatusCard.tsx:301`; `HostsActionBar.tsx:165-179` | G3, G4 |
| OpenTelemetry deploy/start/stop/remove (host, bulk) | `apply_deployment_plan` | `HostInfoTab.tsx:238-258`, `HostSoftwareTab.tsx:113-117`, `Hosts.tsx:404-425` | macOS, SUSE, Alpine, Arch, OpenBSD, NetBSD (G7, G8) |
| Graylog attach | `apply_deployment_plan` | `GraylogAttachmentModal.tsx:111-115` | macOS; Windows without sidecar (G8) |
| SSH key / certificate deploy | `apply_deployment_plan` / `deploy_files` | `HostUserAccessTab.tsx:147`, `HostCertificatesTab.tsx` | path conventions per OS (AGENT) |
| Hypervisor enable/initialize | `enable_wsl`, `initialize_lxd`, `initialize_kvm`, `initialize_vmm`, `initialize_bhyve` | `HostChildHostsTab.tsx:145-218` | platform-filtered and status-driven, but not `commands` |
| Update child agent | plan via container_engine | child-host actions | KVM/bhyve/vmm children -> 502 (G23) |

Done right already (the pattern to copy): backups Equip/run/restore (`HostBackupCard.tsx:134-259`, server `equipped`/reason from the capability report, `be/services/backup_jobs.py:200-221`, `be/services/backup_equip.py:99-100`), cloud backup (`wrong_platform` labels), config-management prereq status, smartmontools recommendation, clock resync, malware blind spots, package-manager repair -- each computes eligibility server-side from the capability report and returns a reason code the UI translates.
