# ROADMAP 28.16 platform parity audit: sysmanage-agent (src/ and installer/)

Read-only audit, 2026-12-13.  Repository: /home/bceverly/dev/sysmanage-agent.  NFS backup
transport ignored throughout (being removed); `list_nfs_peers` marked out of scope.
Paths are relative to `src/sysmanage_agent/` unless they start with `installer/`,
`packaging/`, `main.py`, `Makefile` or `.github/`.  Built by five parallel readers
(A packages/updates, B system control, C collectors, D backups, E installers); the top
claims were re-checked by hand (update_system, user/group sudo, Windows service restart,
systemd-only service status, log timestamps, Alpine apt fallback, encrypted-restore key
staging, firewall collector privilege, wmic).

Command inventory: 110 command types in `core/agent_utils.py:347-469`
(`_get_command_handlers`), plus `generic_command` (unwrapped at `:511`).  Periodic
reports: `communication/data_collector.py:352-436` and the loops in `main.py:712-733`.

Platform columns, everywhere: Deb/Ubuntu | RHEL/EL9-10 | Fedora | AL2023 | openSUSE/SLES |
Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak.

## The fact behind most gaps: who the agent runs as

| Build | Runs as | Privilege path |
|---|---|---|
| Deb/Ubuntu, RHEL family, Fedora, AL2023, openSUSE/SLES, Arch | `sysmanage-agent` (systemd `User=`, `installer/*/sysmanage-agent.service:9`) | `sudo -n` + per-package sudoers allowlist |
| FreeBSD | `sysmanage-agent` (`installer/freebsd/sysmanage-agent.rc:26,57`) | `sudo -n` |
| NetBSD | `sysmanage-agent` via `su -m` (`installer/netbsd/sysmanage_agent.rc:24,62`) | `sudo -n`, only if sudo was already installed (`installer/netbsd/+INSTALL:86-96`) |
| Alpine | root (`installer/alpine/sysmanage-agent.initd:7-14`); sudo not a dependency; sudoers file never installed | none needed, but ~20 code sites prefix `sudo` unconditionally |
| OpenBSD release package | root (`installer/openbsd/files/sysmanage_agent.rc:6`, `daemon_user` commented out); OpenBSD has no sudo | none needed |
| macOS .pkg | root LaunchDaemon (`Makefile:1312-1348`) | none needed |
| macOS Homebrew | the invoking user (`packaging/homebrew/sysmanage-agent.rb:94-109`); formula cannot build today (E-16) | none |
| Windows x64 / ARM64 | LocalSystem (NSSM, `installer/windows/create-service.ps1:186-220`) | none needed |
| snap classic (`installer/ubuntu-snap`, NOT published, broken: E-11) | root, unconfined | host sudo |
| snap strict (`installer/ubuntu-snap-strict`, the published snap) | root inside strict confinement; "read-only monitoring" by design | none possible |
| Flatpak | the desktop user, sandboxed, systemd --user | none possible |

Handlers that call root-only tools with no `sudo` prefix and no sudoers rule, or that
refuse when euid != 0, work on the root builds and fail on the eight unprivileged ones,
while `core/agent_privileges.py:76-110,249-255` (`is_running_privileged`) reports those
eight as privileged -- so the server believes they can.

## (1) Summary: GAP cells by platform

Deduplicated matrix below (112 rows; rows covered by two readers kept once, the collector
reader's verdict preferred).  A "GAP" cell includes partial gaps ("GAP(p)": fails on some
releases, processors or filesystems).  The snap column is the classic snap in blocks A, B
and D and the STRICT (published) snap in block C, so its total mixes both; the strict snap
fails every mutating command by design (A28, G-29, D17) and that is counted once per block.

| | Deb/Ubu | RHEL | Fedora | AL2023 | SUSE | Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| GAP cells (matrix) | 21 | 22 | 20 | 30 | 31 | 37 | 33 | 39 | 18 | 44 | 18 | 17 | 17 | 21 | 90 |
| Installer/packaging gaps (section 6) | 1 | 1 | 0 | 1 | 1 | 3 | 1 | 4 | 4 | 4 | 3 | 3 | 4 | 3 | 2 |

Numbered gap entries in section 3: A1-A32 (32), G-1-G-30 (30), C1-C29 (29), D1-D17 (17),
E-1-E-24 (24) = 132 entries (several entries cover many platforms; a few overlap across
readers and are cross-referenced).

### The 10 most serious

1. **Unprivileged builds cannot do privileged work (8 platforms: Deb/Ubuntu, RHEL family,
   Fedora, AL2023, SUSE, Arch, FreeBSD, NetBSD).** User/group create/delete run `useradd`
   etc. with no sudo (`operations/user_account_operations.py:775-802`, G-1);
   `change_hostname` uses `sudo hostnamectl`/`tee`/`hostname` with no rule in any sudoers
   (`operations/hostname_operations.py:111,131,149,258,311`, G-4/G-5); `kill_process` and
   `quarantine_file`/`restore_file` act in-process as the agent user
   (`collection/process_collection.py:190`, G-8, C7, C23); `resync_clock` refuses unless
   root (`operations/clock_resync.py:55-59,165`, G-9); BSD `service_control` runs without
   sudo (`core/agent_utils.py:847-867`, G-10); `apply_config_profile` runs Ansible without
   become (`operations/config_mgmt_operations.py:289-320`, G-16).  None suppressed in
   capabilities.  Fix: sudo -n + exact sudoers rules or a root helper, and a privilege
   table in capability_probes (M-L overall).
2. **`update_system` fails on every platform** (`operations/system_control.py:226-227`
   calls `UpdateDetector().update_system()`, which no detector defines, A2) and
   **`uninstall_packages` works only with apt** ("Uninstall not implemented" elsewhere;
   deployment-plan removals use the same path, A1).
3. **Capability reporting does not reflect most gaps.** `core/capability_probes.py` has no
   sandbox (snap strict, Flatpak), privilege, or per-distro awareness for anything except
   virtualization, Ubuntu Pro, config management, malware scan, backups and cleanup; the 19
   child-host stub commands (`operations/child_host_ops_stub.py`) always refuse yet are
   advertised everywhere.  Every row of item 1, 2, 4-10 is offered by the UI.
4. **Firewall status is false "no firewall" on Deb/Ubuntu, AL2023, Arch, FreeBSD, NetBSD**:
   iptables/nft/pf/ipfw/npf are read without sudo although the sudoers allow several
   (`operations/firewall_collector.py:166-181`, C9/C10); macOS ignores the Application
   Firewall (C11).  A security-relevant wrong answer, not just a missing one.
5. **Windows service and child-host handling.** `service_control restart` only stops the
   service and reports success (`core/agent_utils.py:841`, G-11); `get_service_status` and
   legacy `restart_service` know only systemd (`core/agent_utils.py:942`,
   `operations/system_control.py:242`, G-12/G-13 -- also Alpine, BSDs, macOS); WSL
   instances never listed because listing runs `sh -c` (`communication/child_host_reporter.py:339-352`, G-24).
6. **Alpine is largely unserved**: `install_package(s)` falls back to `apt-get`
   (`collection/update_detection.py:224-243`, A3), the package catalog is empty (A25), no
   reboot-required (A24), roles find no packages (C5), busybox has no `useradd` (G-2), and
   unconditional `sudo` prefixes with sudo not a dependency (E-2).
7. **Encrypted restore/browse impossible on macOS, Windows x64/ARM64 and NetBSD**: no key
   staging path off Linux/BSD (`backup/key_files.py:158-173,219-221`) and no NetBSD sudoers
   `tee` rule (D1-D3); advertised anyway.
8. **BSD storage and package correctness**: OpenBSD/NetBSD report every disklabel partition
   node as a zero-size disk (`collection/hardware_collector_bsd.py:346-376`, C2, the t480
   issue); FreeBSD 14+ NVMe disks missing (C3); NetBSD "auto" installs with FreeBSD's `pkg`
   (A4); FreeBSD `pkg upgrade`/`pkg update` run unprivileged so updates fail and scans are
   stale (A5/A6).
9. **Release upgrades**: detected Ubuntu/Fedora/openSUSE release upgrades can never apply
   (hyphen vs underscore manager names, A7); `os_release_upgrade` knows four methods
   (`operations/system_control.py:336-376`, A9); FreeBSD's `freebsd-update` path cannot run
   (A10); RHEL `fips-mode-setup` has no sudoers rule and is gone on EL10 (G-19).
10. **Self-upgrade still wrong in places**: strict snap runs `snap refresh` with no
    snapd-control plug or snap binary (E-13); FreeBSD downloads the generic package, which
    is the FreeBSD 14 build, onto 15 (E-21); deb/rpm hosts installed from a file report
    success without upgrading (A30/E-23).  Also third-party repositories key on os-release
    `ID` only, so AL2023/Oracle/SLES/Alpine/Arch are "Unsupported", and
    delete/enable/disable refuse every non-Linux OS (A11/A12/A13).

Roadmap known-gap list, status from code: Arch PKGBUILD is FIXED in the tree (E-1, small
leftovers); Flatpak self-update works via exit 75 + `flatpak update` in the user unit
(E-15); Windows 11 24H2 wmic is FIXED (`collection/windows_cim.py` falls back to CIM; the
only wmic caller, `collection/hardware_collector_windows.py`, goes through it); OpenBSD
partition nodes still open (C2); OpenBSD "local time labeled UTC" is every platform
(`main.py:312-314` puts `%(asctime)s` -- local time -- inside a `[... UTC]` label after
the formatter's own real-UTC prefix, `utils/logging_formatter.py:23-32`, C1); NetBSD
+BUILD_INFO still hard-codes OS_VERSION/MACHINE_ARCH (E-9).

## (2) Full matrix

Cells: W works, NA does not apply (reason in section 4), GAP fails / refuses / returns
empty (section 3), GAP(p) partial, ? unverified (section 7).


### A. Packages, updates, repositories, self-upgrade (snap column = classic snap)

| Command / collector | Deb/Ubu | RHEL | Fedora | AL2023 | SUSE | Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| install_package | W | W | W | W | W | GAP | W | W | W | GAP | W | W | W | W | GAP |
| install_packages (UUID batch) | W | W | W | W | W | GAP | W | W | W | GAP | W | W | W | W | GAP |
| uninstall_packages | W | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP |
| update_system | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |
| check_updates + periodic scan (package updates) | W | W | W | W | W | W | W | GAP | W | W | W | W | W | W | GAP |
| apply_updates (package managers) | W | W | W | W | W | W | W | GAP | W | W | W | GAP | GAP | W | GAP |
| apply_updates disk preflight (update_disk_preflight) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| Base-system / security patch detection | W | W | W | GAP | W | W | W | GAP | W | GAP | W | W | W | W | GAP |
| Release upgrade: detect + apply via apply_updates | GAP | GAP | GAP | GAP | GAP | GAP | NA | GAP | W | GAP | GAP | GAP | GAP | GAP | GAP |
| os_release_upgrade | GAP | GAP | W | GAP | GAP | GAP | NA | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP |
| collect_available_packages (catalog) | W | W | W | W | W | GAP | W | W | W | W | W | W | W | W | GAP |
| enable_package_manager | W | ? | W | ? | ? | GAP | GAP | NA | NA | NA | GAP | W | W | W | GAP |
| repair_package_manager | W | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | NA | NA | NA | W | GAP |
| package_cleanup | W | W | W | W | W | NA | W | W | W | W | W | W | W | W | GAP |
| list_third_party_repositories + periodic repo report | W | W | W | GAP | GAP | GAP | GAP | W | NA | W | W | W | W | W | GAP |
| add_third_party_repository | W | W | W | GAP | GAP | GAP | GAP | GAP | NA | GAP | W | W | W | W | GAP |
| delete_third_party_repositories | W | W | W | GAP | GAP | GAP | GAP | GAP | NA | GAP | GAP | GAP | GAP | W | GAP |
| enable_/disable_third_party_repositories | GAP | W | W | GAP | GAP | GAP | GAP | GAP | NA | GAP | NA | GAP | GAP | GAP | GAP |
| install_/remove_gpg_key (host keyring) | ? | ? | ? | ? | ? | W | ? | ? | W | ? | W | W | W | W | GAP |
| install_/remove_gpg_key (target_username) | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | W | GAP | GAP | GAP | GAP | W | GAP |
| update_agent (self-upgrade) | ? | W | W | ? | ? | W | ? | W | W | ? | W | W | W | W | ? |
| Package holds marked in update scan | W | W | W | W | W | GAP | GAP | W | NA | NA | ? | ? | ? | W | GAP |
| Software inventory (installed packages) | W | W | W | W | W | W | W | W | W | W | W | ? | ? | W | GAP |
| Package sources (restore-drill source list) | W | W | W | W | W | GAP | GAP | ? | ? | ? | ? | ? | ? | W | GAP |
| agent_release_updates ("newer agent" in scan) | ? | W | W | ? | ? | W | W | W | W | W | W | W | W | W | GAP |
| restate_release_updates | W | W | W | GAP | GAP | W | GAP | W | W | W | W | W | W | W | GAP |
| package_manager_health (in scan) | W | W | W | W | GAP | GAP | GAP | W | GAP | GAP | NA | NA | NA | W | GAP |

### B. System control, users, services, virtualization (snap column = classic snap)

| Command / collector | Deb/Ubu | RHEL | Fedora | AL2023 | SUSE | Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| execute_shell | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| execute_script | W | W | W | W | W | ? | W | GAP | GAP | GAP | W | W | W | W | GAP |
| execute_command_sequence | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| deploy_files | W | W | W | W | W | W | W | GAP | W | GAP | W | W | W | W | GAP |
| apply_deployment_plan | W | W | W | W | W | W | W | GAP | W | GAP | W | W | W | W | GAP |
| apply_config_profile | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | W | GAP | W | W | W | W | GAP |
| run_query_pack | W | W | W | W | W | W | W | W | W | W | W | W | W | W | ? |
| restart_service | W | W | W | W | W | GAP | W | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP |
| service_control | W | W | W | W | W | W | W | GAP | W | GAP | W | GAP | GAP | W | GAP |
| get_service_status | W | W | W | W | W | GAP | W | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP |
| reboot_system | W | W | W | W | W | ? | W | W | W | W | W | W | W | W | GAP |
| shutdown_system | W | W | W | W | W | ? | W | W | W | W | W | W | W | W | GAP |
| fips_enable / fips_disable | W (Ubuntu) / NA (Debian) | GAP | GAP | GAP | GAP (SLES) / NA (openSUSE) | NA | NA | NA | NA | NA | NA | W | W | W | GAP |
| ubuntu_pro_attach / detach / enable_service / disable_service | W (Ubuntu) / NA (Debian) | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | W | GAP |
| ensure_swap / remove_swap | W | W | GAP | W | ? | W | W | GAP | W | W | NA | NA | NA | W | GAP |
| create_host_user | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP | W | W | W | W | GAP |
| create_host_group | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP | W | W | W | W | GAP |
| delete_host_user | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP | W | W | W | W | GAP |
| delete_host_group | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP | W | W | W | W | GAP |
| change_hostname | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | W | W | W | W | GAP |
| resync_clock | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | W | GAP | W | W | W | W | GAP |
| get_capabilities | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| get_system_info / update_os_version / update_hardware / update_user_access (dispatch only) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| Legacy child-host command types (19, stub) | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA |
| Child-host listing (periodic child_host_list_update) | W | W | W | W | W | ? | W | GAP | GAP | GAP | GAP | GAP | GAP | W | GAP |
| Child-host lifecycle via engine plans (agent side: privileges) | W | W | W | W | W | W | W | GAP | W | GAP | GAP | W | W | W | GAP |
| WSL keepalive (periodic) | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | W | W | NA | NA |

### C. Periodic collectors and collector-backed commands (snap column = STRICT snap (the published one))

| Command / collector | Deb/Ubu | RHEL | Fedora | AL2023 | SUSE | Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| os_version_update (OS info) / update_os_version | W | W | W | W | W | W | W | W | W | W | W | W | W | ? | GAP |
| fips_compliance_update | W | W | W | W | W | W | W | NA | NA | NA | NA | W | W | W | ? |
| hardware_update: CPU / memory / network | W | W | W | W | W | W | W | W | W | W | W | W | W | W | ? |
| hardware_update: storage inventory | W | W | W | W | W | W | W | GAP | GAP | GAP | W | W | W | W | ? |
| hardware identity (UUID / serials) | W | W | W | W | W | W | W | W | W | GAP | W | W | W | ? | GAP |
| user_access_update / update_user_access | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| host_certificates_update / collect_certificates | W | W | W | W | W | W | W | W | W | W | W | W | W | ? | GAP |
| role_data / collect_roles | W | W | W | W | W | GAP | W | W | GAP | GAP | W | W | W | GAP | GAP |
| process_status_update / collect_processes | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| kill_process | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | W | GAP | W | W | W | GAP | GAP |
| antivirus_status_update (ClamAV / rootkit tools) | W | W | W | W | W | ? | ? | W | W | W | W | W | W | GAP | GAP |
| commercial_antivirus_status_update | W | W | W | W | W | W | W | NA | NA | NA | W | W | W | GAP | GAP |
| firewall_status_update | GAP | ? | ? | GAP | ? | W | GAP | GAP | W | GAP | GAP | W | W | GAP | GAP |
| graylog_status_update | W | W | W | W | W | GAP | W | W | W | W | GAP | W | W | GAP | GAP |
| host_metrics | W | W | W | W | W | W | W | W | ? | W | W | W | W | W | GAP |
| time_status_update | W | W | W | W | W | GAP | W | W | W | W | ? | W | W | ? | GAP |
| hardware_health_update (periodic) | W | W | W | W | W | W | W | GAP | W | GAP | W | W | W | GAP | GAP |
| hardware events (immediate report) | GAP | GAP | GAP | GAP | GAP | W | GAP | ? | GAP | GAP | GAP | W | W | GAP | GAP |
| compliance_evidence_update / collect_compliance_evidence | W | W | W | W | W | GAP | W | W | W | W | W | W | W | GAP | GAP |
| reboot_status_update / check_reboot_status | W | W | W | W | W | GAP | W | W | W | W | W | W | W | ? | GAP |
| boot unlock (console prompt on reboot) | W | W | W | W | W | W | W | W | W | W | W | W | W | ? | GAP |
| package_manager_health (periodic) | W | W | W | W | GAP | GAP | GAP | W | GAP | GAP | NA | NA | NA | GAP | GAP |
| facts, native provider (run_query_pack, fact coverage) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| facts: listening_ports table | W | W | W | W | W | W | W | GAP | W | GAP | W | W | W | W | ? |
| facts: sysmanage_process_packages table | W | W | W | W | W | GAP | GAP | W | W | W | W | GAP | GAP | GAP | GAP |
| facts: osquery provider (opt-in) | W | W | W | W | W | ? | W | W | NA | NA | W | W | ? | GAP | GAP |
| run_malware_scan | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP | GAP |
| quarantine_file / restore_file | GAP | GAP | GAP | GAP | GAP | W | GAP | GAP | W | GAP | W | W | W | GAP | GAP |
| network discovery, passive (configure_network_discovery) | W | W | W | W | W | W | W | GAP | W | GAP | W | GAP | GAP | GAP | GAP |
| run_network_sweep | W | W | W | W | W | W | W | W | W | W | W | W | W | ? | ? |
| sync_custom_metrics (custom metric samples) | W | W | W | W | W | W | W | W | W | W | W | GAP | GAP | ? | ? |
| collect_diagnostics | W | W | W | W | W | GAP | W | GAP | GAP | GAP | GAP | W | W | GAP | GAP |
| public IP refresh | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| TLS report / clock probe (heartbeat extras) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| WSL info | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | W | W | NA | NA |
| agent log timestamps | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP | GAP |

### D. Backups, cloud backup, off-site copy (snap column = classic snap; strict behaves like Flatpak)

| Command / collector | Deb/Ubu | RHEL | Fedora | AL2023 | SUSE | Alpine | Arch | FreeBSD | OpenBSD | NetBSD | macOS | Win x64 | Win ARM64 | snap | Flatpak |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| backup_configure, host role (capture policy) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| backup_configure, storage role | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | W | GAP |
| backup_configure, self role | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | W | GAP |
| backup_run, host actions (capture, estimate, snapshots, status, list, diff, verify) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| backup_run, storage actions, NFS-free target (prepare, seal, prune, check, protect, sign, copy, retire, clone) | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | W | GAP |
| backup_run, storage actions on a restate-proxy target (proxy service run/start/stop) | W | W | W | W | W | GAP | W | W | NA | NA | NA | NA | NA | W | GAP |
| backup_run, drill_probe (on a restored sandbox copy) | W | W | W | W | W | ? | W | ? | ? | ? | ? | ? | ? | W | NA |
| backup_restore + browse, unencrypted repository | W | W | W | W | W | W | W | W | W | W | W | W | W | W | GAP |
| backup_restore + browse, encrypted repository (needs_key) | W | W | W | W | W | W | W | W | W | GAP | GAP | GAP | GAP | W | GAP |
| equip_backup (install / upgrade restate) | GAP(p) | W | W | GAP | GAP(p) | W | GAP | GAP(p) | GAP(p) | GAP(p) | GAP(p) | W | W | ? | GAP |
| equip_backup with proxy (restate-proxy on a storage host) | W | GAP | W | GAP | GAP | GAP | GAP | W | NA | NA | NA | NA | NA | ? | GAP |
| check_backup_storage (TCP/TLS reach) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| list_nfs_peers | out of scope (NFS transport being removed) | | | | | | | | | | | | | | |
| cloud_backup_enable / run / remove (iCloud Photos, storage host) | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | ? | GAP |
| cloud_drive_run (rclone) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | NA | NA | NA | NA | NA | ? | GAP |
| cloud_dav_run (vdirsyncer) | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | ? | GAP |
| cloud_notes_run (Notes from iCloud, pyicloud) | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | ? | GAP |
| cloud_notes_export (Notes from a Mac) | NA | NA | NA | NA | NA | NA | NA | NA | NA | NA | W | NA | NA | NA | NA |
| offsite_cloud_run (S3 Glacier copy) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | GAP(p) | W | NA | NA | NA | NA | NA | ? | GAP |
| Heartbeat: backup_tools versions (restate / restate-proxy) | W | W | W | W | W | W | W | W | W | W | W | W | W | W | W |
| Update scan: restate-release entries + apply | W | GAP(p) | W | GAP | GAP(p) | GAP(p) | GAP | W | W | W | W | W | W | W | NA |
| Storage daily re-audit | W | W | W | W | W | W | W | W | NA | NA | NA | NA | NA | W | NA |
| Stay awake during a run (idle-sleep hold) | GAP(p) | W | W | W | GAP(p) | W | GAP(p) | GAP(p) | GAP(p) | GAP(p) | W | W | W | GAP(p) | NA |


Matrix notes from the readers:

- Deb/Ubu column mixes Ubuntu and Debian; where they differ the cell takes the worse one and the GAP/? entry says which.
- SUSE column mixes openSUSE Leap, Tumbleweed and SLES; SLES fails several ID checks (os-release `ID=sles`), called out per entry.
- Windows x64 and ARM64 are identical in this scope except self-upgrade, which already picks the arm64 MSI (`operations/agent_self_upgrade.py:84-86`).

- Linux columns are W for configure/run/restore once restate is installed. Where the agent
  cannot install restate (AL2023, Arch, SLES/Leap 15, Ubuntu interim releases, BSD arm64)
  the gap is in the equip_backup row, not repeated in every row.
- Linux "W" for storage/self/off-site assumes ZFS or btrfs; off-site is ZFS-only (GAP 9).
- Stay awake: servers do not idle-sleep, so the RHEL/AL2023/Alpine/Fedora cells are marked
  W as "nothing to do". The GAP(p) cells are distributions and BSDs that commonly run on
  laptops (t480 is an OpenBSD laptop in production).


## (3) Every GAP, with file:line, failure, fix idea and size


### A. Packages, updates, repositories, GPG, self-upgrade, release upgrade

GAP-A1. **uninstall_packages works only with apt.** Platforms: RHEL, Fedora, AL2023, openSUSE/SLES, Alpine, Arch, FreeBSD, OpenBSD, NetBSD, macOS, Win x64, Win ARM64, Flatpak.
`operations/package_operations.py:89-90` maps `"auto"` to `"apt"` unconditionally (install was fixed for this on 2026-11-05 at `operations/package_installation_helpers.py:136-140`; uninstall never was).  Any non-apt manager lands in `_process_non_apt_uninstall` (`operations/package_operations.py:122-146`, called at `:470-475`), which fails every package with "Uninstall not implemented for %s package manager".  Deployment-plan removal steps use the same path (`:430-433`), so they fail too.
Fix: add `_uninstall_with_<mgr>` beside each `_install_with_<mgr>` (dnf/yum remove, zypper rm, apk del, pacman -R, pkg delete, pkg_delete, pkgin remove, brew uninstall as owner, winget/choco uninstall) and resolve "auto" through `_host_package_manager()`.  The sudoers files already allow all of these (FreeBSD `pkg delete *`, NetBSD `pkg_delete *`/`pkgin *`, Alpine `apk del *`, Arch `pacman *`, rpm `dnf`/`zypper`).  Size M.

GAP-A2. **update_system fails on every platform.** `operations/system_control.py:220-231` calls `UpdateDetector().update_system()`; no detector defines `update_system` (grep finds none), so `collection/update_detection.py:92-98` `__getattr__` raises AttributeError, caught and returned as failure (the outer `success: True` wrapper is never reached: the exception path returns `success: False`).  Advertised everywhere in group `os_updates` (`core/capabilities.py:117-122`).
Fix: implement it as "detect, then apply every non-held update" over the existing detector, or delete the handler and capability.  Size S.

GAP-A3. **install_package(s) on Alpine runs apt-get.** `collection/update_detection.py:224-243`: the Linux preference list is `apt, dnf, yum, pacman, zypper` (no `apk`), and when none is found it returns `managers[0]` = `"apt"`.  There is no `_install_with_apk` in `collection/update_detection_linux.py` (methods at `:426-580`).  So "auto" (what the Install dialog sends) runs `sudo apt update` on Alpine and fails; an explicit `"apk"` fails with "Unsupported package manager: apk" (`collection/update_detection.py:205-213`).
Fix: add `apk` to the list and `_install_with_apk` (`apk add`; the agent is root on Alpine, sudoers also allows `apk add *`).  Size S.

GAP-A4. **install_package(s) on NetBSD with "auto" runs FreeBSD's pkg.** `collection/update_detection.py:230-232` returns `"pkg"` for every BSD; `collection/update_detection_bsd.py:603-611` then takes the non-OpenBSD branch and runs `sudo pkg install -y <name>` -- NetBSD has no `pkg`.  `_install_with_pkgin` exists (`:644-672`) but only an explicit `"pkgin"` reaches it.
Fix: return `"pkgin"` on NetBSD (`"pkg"` FreeBSD, `"pkg"`->pkg_add branch OpenBSD).  Size S.

GAP-A5. **FreeBSD apply_updates runs pkg without sudo.** `collection/update_detection_bsd.py:134-143`: `["pkg", "upgrade", "-y"] + names`, no privilege prefix, while the agent runs as `sysmanage-agent` (`installer/freebsd/sysmanage-agent.rc:26,57`).  Fails with "insufficient privileges" for every package.  The sudoers already grants it (`installer/freebsd/sysmanage-agent.sudoers:21` and the `/usr/local/sbin/pkg` twin).
Fix: `sudo -n /usr/local/sbin/pkg upgrade -y ...` (via `run_batch` like pkgin/pkg_add).  Size S.

GAP-A6. **FreeBSD update scan reads a stale catalog.** `collection/update_detection_bsd.py:81-83` runs `pkg update -q` unprivileged; it cannot refresh `/var/db/pkg/repos`, the failure is ignored (`check=False`), and `pkg version -vRl <` compares against whatever catalog root last fetched.  Updates published since are missed silently.  Sudoers allows `pkg update` (`installer/freebsd/sysmanage-agent.sudoers:18,23`).
Fix: `sudo -n pkg update -q` and log the failure like Linux's `_refresh` (`collection/linux_update_detectors.py:39-56`).  Size S.

GAP-A7. **Detected release upgrades cannot be applied (manager-name mismatch).** Platforms: Ubuntu, Fedora, openSUSE, snap.
Detection emits `"ubuntu-release"` / `"fedora-release"` / `"opensuse-release"` (`collection/linux_system_update_detectors.py:250,287,324`); the apply dispatch keys are `"ubuntu_release"` / `"fedora_release"` / `"opensuse_release"` (`collection/update_detection_linux.py:371-373`), so applying one fails with "Unsupported package manager: ubuntu-release" (`:376-386`).  Unless the server rewrites the name (check server `update_apply` / validator), these never work.
Fix: accept both spellings in the dispatch (or rename one side).  Size S.

GAP-A8. **Release-upgrade detection missing or broken.** Platforms: Debian, RHEL family, AL2023, SLES, Alpine, FreeBSD, NetBSD, Windows.
- Linux: `collection/update_detection_linux.py:256-262` detects only `ubuntu`, `fedora`, `opensuse*` (by os-release `ID`).  Debian (12 -> 13), RHEL/Alma/Rocky (leapp / ELevate), AL2023 (`dnf check-release-update`), SLES (`ID=sles`, SUSEConnect migration), Alpine (new `v3.x` branch) report nothing.
- FreeBSD: detection deliberately deferred to the server's OS-lifecycle registry (`collection/update_detection_bsd.py:512-550`), but the agent-side apply path for `"freebsd-upgrade"` is broken: `_run_freebsd_upgrade_command` runs `freebsd-update upgrade -r RELEASE` with the literal word RELEASE, unprivileged, interactively (`:243-272`, used by `:313-357`).  Dead code that would fail if reached.
- NetBSD: nothing (no sysupgrade / release check).
- Windows: see GAP-A20.
Fix: per-distro detectors (S each) plus deleting or repairing the FreeBSD apply path (route it to os_release_upgrade).  Size M overall.

GAP-A9. **os_release_upgrade knows four methods.** `operations/system_control.py:336-376`: `do-release-upgrade`, `zypper-dup`, `dnf-system-upgrade`, `freebsd-update`; anything else returns "Unknown release-upgrade method".  Missing:
- Debian: no `do-release-upgrade` (Ubuntu-only tool); needs a sources rewrite + `apt full-upgrade`.
- RHEL / Alma / Rocky / CentOS Stream / OL: `dnf system-upgrade` does not exist on EL; needs leapp (RHEL) or ELevate.
- AL2023: `dnf upgrade --releasever=<v>` (no system-upgrade plugin).
- openSUSE Leap and SLES: `zypper dup` without `--releasever` stays on the current release (works only for Tumbleweed); SLES needs `SUSEConnect`/`zypper migration`.
- Alpine: edit `/etc/apk/repositories` to the new branch, `apk upgrade --available`.
- OpenBSD: `sysupgrade` exists only via apply_updates (`collection/update_detection_bsd.py:178-241`), not as a method here.
- NetBSD: `sysupgrade auto` (pkgsrc `sysupgrade`).
- macOS: `softwareupdate --fetch-full-installer` / `startosinstall` (and GAP-A22).
- Windows: feature update via Windows Update COM.
The agent does not report which methods it implements, so the server cannot tell (section 4).
Fix: one method per OS family; report the method list in capabilities.  Size L overall (S-M per method).

GAP-A10. **os_release_upgrade on FreeBSD cannot run.** `operations/system_control.py:367-370` builds `sudo PAGER=cat freebsd-update -r <v> upgrade && sudo PAGER=cat freebsd-update install`.  (a) `sudo VAR=value` is refused without SETENV -- the same file says so at `:338-339`; (b) `freebsd-update` has no rule in `installer/freebsd/sysmanage-agent.sudoers` (only pkg, service, sysrc, ...); (c) `upgrade` asks "Does this look reasonable (y/n)?" and waits on a closed stdin.
Fix: put `PAGER=cat` before `sudo` with `env_keep += PAGER`, add `/usr/sbin/freebsd-update` rules, answer with `--not-running-from-cron` and a `yes |`-equivalent; the 3-step `install` (kernel, reboot, userland) also needs a post-reboot continuation.  Size M.

GAP-A11. **Repository commands key on os-release `ID` only.** Platforms: AL2023 (`amzn`), Oracle Linux (`ol`), SLES (`sles`), Alpine, Arch.
`operations/repository_operations.py:22-25` families: `ubuntu, debian` / `fedora, rhel, centos, rocky, alma` / `opensuse, suse`; `_detect_linux_distro` reads only `ID=` (`:106-122`), and the substring test `"suse" in "sles"` is False, so SLES matches no family.  Result: list returns `[]` (`:55-66`), add/delete/enable/disable return "Unsupported distribution" (`:147,221,283,346`).  The periodic third-party-repository report is therefore always empty on these hosts.  Alpine (`/etc/apk/repositories`) and Arch (`/etc/pacman.conf` sections) have no handler at all.
Fix: use `ID_LIKE` as well; add apk and pacman handlers.  Size M.

GAP-A12. **delete / enable / disable refuse every non-Linux OS.** Platforms: macOS, FreeBSD, NetBSD, Win x64, Win ARM64.
`operations/repository_operations.py:238-240`, `:300-302`, `:363-365` return "Unsupported operating system" for `system != "Linux"`, although list and add exist for Darwin, FreeBSD, NetBSD and Windows (`:68-79`, `:149-171`).  The UI can add a tap/source it can never remove.
Fix: `brew untap`; FreeBSD `enabled: no` / remove the `.conf`; NetBSD edit `repositories.conf`; Windows `choco source remove|disable|enable`, `winget source remove`.  (Homebrew taps have no enable/disable: NA there.)  Size M.

GAP-A13. **apt enable/disable is a silent no-op on deb822 sources.** Platforms: Ubuntu 24.04+, Debian 13, snap.
`operations/linux_repository_operations.py:332-370` runs `sed -i 's/^# *deb /deb /'` / `'s/^deb /# deb /'` on the file.  deb822 `.sources` files (Ubuntu 24.04+ default, and what `add-apt-repository` writes there) have `Types: deb` lines, so nothing changes and the command reports success.  The listing already parses deb822 (`:67-150`).
Fix: toggle `Enabled: no` for `.sources` files.  Size S.

GAP-A14. **FreeBSD add_third_party_repository writes as the unprivileged user.** `operations/bsd_macos_repository_operations.py:218-229`: `os.makedirs("/usr/local/etc/pkg/repos")` and `aiofiles.open(... "w")` as `sysmanage-agent` -> PermissionError.
Fix: write a temp file and `sudo -n /usr/bin/install` it (already allowed, `installer/freebsd/sysmanage-agent.sudoers`).  Size S.

GAP-A15. **NetBSD add_third_party_repository is the wrong model and unprivileged.** `operations/bsd_macos_repository_operations.py:301-330`: `git clone <url> /usr/pkgsrc/<name>` as `sysmanage-agent` (no write access; git usually not installed).  A pkgsrc source tree is not a binary repository; pkgin reads `/usr/pkg/etc/pkgin/repositories.conf`.
Fix: append to `repositories.conf` via `sudo install`, then `sudo pkgin update`.  Size S-M.

GAP-A16. **enable_package_manager: no pacman/apk path; Homebrew always manual.** Platforms: Alpine, Arch, macOS.
`operations/package_manager_operations.py:55-75` finds only apt, dnf, zypper, so enabling Flatpak on Arch or Alpine fails "No supported package manager found".  `_enable_homebrew` (`:301-323`) always returns "requires manual intervention".
Fix: add pacman and apk; Homebrew: run the official installer `NONINTERACTIVE=1` as the console user (the agent is root; Homebrew refuses root).  Size M.

GAP-A17. **repair_package_manager is advertised where it cannot repair.** Platforms: RHEL, Fedora, AL2023 (dnf: checked, "not_repairable"), openSUSE/SLES, Alpine, Arch (nothing checked), OpenBSD, NetBSD (suppressed, but no check exists).
`collection/package_manager_health.py:64-76` (managers: dpkg, dnf, FreeBSD pkg), `:168-178` (repairs: dpkg, pkg only), `:215-222` (`unavailable_reason` returns None for every Linux).  Alpine's sudoers even grants `apk fix *` (`installer/alpine/sysmanage-agent.sudoers:16`) for a repair that does not exist.
Fix: `apk fix`, `zypper verify`, pacman stale-lock cleanup + `pacman -Dk`, OpenBSD `pkg_check`, NetBSD `pkg_admin check`; and suppress the command where `repair_steps` is None.  Size M.

GAP-A18. **GPG into a target user's keyring needs root the agent does not have.** Platforms: Deb/Ubuntu, RHEL, Fedora, AL2023, SUSE, Arch, FreeBSD, NetBSD (agent unprivileged, no sudoers rule for `su`), macOS (BSD `su` has no `-s`), Windows (unsupported by design), Flatpak.
`operations/gpg_operations.py:151-162` wraps gpg in `su -s /bin/sh <user> -c ...`; `_ensure_gnupg_dir`/`_chown_to_user` (`:90-127`, `:460-471`) chown as the agent.  On FreeBSD `su -s` means "MAC label", not shell.  Windows imports into SYSTEM's keyring with a note (`:437-442`).
Fix: `sudo -n -u <user> -H gpg ...` with a narrow sudoers rule (Linux/FreeBSD/NetBSD), `sudo -u` / `launchctl asuser` on macOS (root).  Size M.

GAP-A19. (unverified, see section 5) host-level GPG import on unprivileged agents lands in the agent account's own keyring (`HOME=/opt/sysmanage-agent`, `installer/ubuntu/sysmanage-agent.service:72`; FreeBSD/NetBSD users have no created home), not root's -- `operations/gpg_operations.py:426-428`.

GAP-A20. **Windows feature (version) upgrades depend on a module nothing installs.** Platforms: Win x64, Win ARM64.
Detection uses `Get-WUList` (`collection/update_detection_windows_system.py:185-194`) and apply uses `Install-WindowsUpdate ... -AutoReboot` (`collection/update_detection_windows_apply.py:475-490`), both from PSWindowsUpdate, which neither the MSI nor the agent installs (grep: only these two files mention it).  Detection silently finds nothing; apply fails; if the module were present, `-AutoReboot` would reboot under the running agent.  (System updates have a COM fallback, `update_detection_windows_system.py:64-67`; this path does not.)
Fix: use `Microsoft.Update.Session` COM like the system-update path, no auto-reboot.  Size M.

GAP-A21. **Windows: scoop updates are listed but cannot be applied.** `collection/update_detection_windows_packages.py:301-322` detects `"scoop"` updates; `_process_windows_manager_updates` (`collection/update_detection_windows_apply.py:667-684`) has no scoop branch -> "Unsupported package manager: scoop".
Fix: `scoop update <app>` (in the profile scoop was installed into), or stop reporting scoop updates.  Size S.

GAP-A22. **macOS: OS updates on Apple Silicon need a volume owner's password.** `collection/update_detection_macos_apply.py:38-61` turns the refusal into a "needs_volume_owner" explanation; neither `mac_app_store` (softwareupdate) nor `macos-upgrade` entries can be applied unattended on arm64.  Apple-imposed; not fixable in the agent alone.
Fix: MDM bootstrap token (L) or document as a platform limit and have the server not offer apply for those rows on arm64 Macs.  Size L / S (document).

GAP-A23. **FreeBSD and NetBSD base-system patches are not detected.** `collection/update_detection_bsd.py:552-581`: OpenBSD gets syspatch, FreeBSD only `pkg`, NetBSD only `pkgin`.  FreeBSD security patches (`freebsd-update fetch` / `updatesready`) and NetBSD base-set updates never appear; the hosts look patched when they are not.
Fix: FreeBSD `sudo -n freebsd-update --not-running-from-cron fetch` then `updatesready` (needs a sudoers rule) or compare `freebsd-version -u` with the release's patch level; NetBSD: compare base sets with the release/security advisories (sysupgrade).  Size M-L.

GAP-A24. **Alpine never reports "reboot required".** `collection/update_detection_base.py:186-206`: no `/var/run/reboot-required` on Alpine; `collection/kernel_state.py:50-66` looks for `/boot/vmlinuz-<release>` or `/usr/lib/modules/<rel>/vmlinuz`, but Alpine installs `/boot/vmlinuz-lts` (unversioned) and `/lib/modules/<rel>/` with no `vmlinuz`.  After an `apk upgrade` of `linux-lts` the host is never flagged.
Fix: running release vs `/lib/modules/*` directories (or `apk info -v linux-lts`).  Size S.

GAP-A25. **Alpine has no available-package catalog.** `collection/package_collector_linux.py:30-38` iterates apt, yum, dnf, zypper, pacman, snap, flatpak -- no apk.  `collect_available_packages` sends an empty catalog, so the Install dialog offers nothing on Alpine.
Fix: `apk list --available` / `apk search -v`.  Size S.

GAP-A26. **Holds are not marked for apk, pacman, Homebrew, winget/choco.** `collection/package_holds.py:40-90` covers `apt-mark showhold`, FreeBSD `pkg lock`, `zypper locks` (dnf versionlock hides locked versions itself).  Alpine pins (`name=ver` in `/etc/apk/world`) and Arch `IgnorePkg`/`IgnoreGroup` are offered for update like any other package (and pacman's `-Su` in `collection/linux_update_applicators.py:482-484` skips them, so they come back "failed" or silently not updated).  Homebrew `brew pin`, `winget pin`, `choco pin`: see section 5.
Fix: parse those files/commands into `package_holds.mark`.  Size S each.

GAP-A27. **Restore-drill package sources only for apt/dnf/zypper.** `collection/package_sources.py:1-20,97` reads apt, yum.repos.d and zypp files only.  Alpine (`/etc/apk/repositories`) and Arch (`/etc/pacman.d/mirrorlist`, `pacman.conf`) report no sources, so a drill sandbox cannot reach their mirrors.  BSD/macOS/Windows depend on whether the drill supports them (section 5).
Fix: add apk and pacman readers.  Size S.

GAP-A28. **Strict snap (`sysmanage-agent-strict`) cannot run any write command, and says it can.** `installer/ubuntu-snap-strict/snapcraft.yaml:22,40-46`: strict confinement with network/system-observe/hardware-observe/mount-observe/log-observe only.  install/uninstall/apply/repos/gpg/os_release_upgrade/enable_package_manager/package_cleanup/repair all invoke host tools (`sudo apt ...`) that do not exist in the sandbox; `update_agent` runs `snap refresh --no-wait sysmanage-agent-strict` (`operations/system_control.py:446-452`) without `snapd-control`.  No code detects the strict snap (no `SNAP_NAME` check in `core/capability_probes.py`).
Fix: detect `SNAP_NAME == "sysmanage-agent-strict"` and suppress every write command with a `sandboxed` reason; update_agent should answer "snapd refreshes this snap automatically".  Size M.

GAP-A29. **Flatpak build: no host packages, no host commands, capabilities unaware.** `installer/flatpak/org.sysmanage.Agent.yaml:9-30` grants no host `/usr`, `/var/lib`, `/etc`, and no `org.freedesktop.Flatpak` talk-name (no `flatpak-spawn --host`; grep finds none in `src/`).  Every row above that reads the host package database (inventory, catalog, update scan, holds, sources, reboot flag) sees the runtime or nothing, and every write command fails.  Only `package_cleanup` is suppressed, and with the misleading reason `wrong_platform` (`operations/package_cleanup.py:185-193`, because no `apt-get`/`dnf` is visible in the sandbox).
Fix: detect `FLATPAK_ID` and suppress with a `sandboxed` reason, document the Flatpak build as monitoring-only; or add `--talk-name=org.freedesktop.Flatpak` and route through `flatpak-spawn --host` (a sandbox escape; reviewers may reject).  Size L (escape) / M (suppress + document).

GAP-A30. **update_agent can report success without upgrading (deb/rpm hosts outside a repository).** Platforms: Debian (the agent's apt repository is Ubuntu's PPA), AL2023 and SLES (unknown COPR/OBS coverage), any deb/rpm host installed from a file.
`operations/system_control.py:462-484` runs `apt-get install --only-upgrade -y sysmanage-agent` / `dnf upgrade -y sysmanage-agent` / `zypper update sysmanage-agent`; all exit 0 when no repository offers a newer version, and the handler answers "Agent updated successfully".  FreeBSD had exactly this bug and was fixed on 2026-12-10 by checking for a repository first (`:537-552`).  `collection/agent_release_updates.py:90-109` likewise assumes these hosts get the agent from a repository, so no "newer agent" is listed for them either.
Fix: check the candidate version (`apt-cache policy`, `dnf list --upgrades`) and fall back to the agent-repository path (which needs a published .deb/.rpm channel in `operations/agent_self_upgrade.py:78-107`).  Size M.

GAP-A31. **install_packages blocks the event loop on every non-apt host.** `operations/package_installation_helpers.py:209-236`: `install_non_apt_packages` calls `UpdateDetector().install_package` synchronously (subprocess up to 300 s per package) inside the async handler (`operations/package_operations.py:343-350`).  The apt path is async and the single `install_package` uses `asyncio.to_thread` (`:209-213`, with a comment about exactly this freeze).  On RHEL, SUSE, Arch, BSD, macOS and Windows a multi-package install freezes heartbeats.
Fix: `await asyncio.to_thread(...)`.  Size S.

GAP-A32. **System/security update classification skips AL2023, SLES and Alpine.** `collection/update_detection_linux.py:230-238` chooses the system-update detector by `ID` in fixed lists: `amzn` and `sles` match none, so `detect_redhat_system_updates` / `detect_suse_system_updates` never run there (package updates still appear via the dnf/zypper detectors, without the system/security marking those detectors add).
Fix: use `ID_LIKE` (`fedora` / `suse`).  Size S.


### B. System control, users, services, virtualization (G-n)

G-1. **create_host_user / create_host_group / delete_host_user / delete_host_group** -- Deb, RHEL, Fed, AL, SUSE, Arch, FreeBSD, NetBSD.
src/sysmanage_agent/operations/user_account_operations.py:216-255 (Linux useradd/groupadd), 478-513 (FreeBSD `pw`), 515-558 (OpenBSD/NetBSD), 560-600 (Linux userdel/groupdel), 685-772 (BSD deletes); all run through `_run_command` at :775-802 with `asyncio.create_subprocess_exec(*cmd)` -- no `sudo`, and no sudoers file grants useradd/userdel/groupadd/groupdel/pw.  On every unprivileged build the tool fails with "Permission denied / cannot lock /etc/passwd".
Fix: prefix `sudo -n` when euid != 0 and add exact-argv sudoers rules (or a root-owned helper like installer/common/malware-scan that validates the name).  Size M.

G-2. **create/delete user/group on Alpine** -- src/sysmanage_agent/operations/user_account_operations.py:219,247,566,597: runs `useradd`/`groupadd`/`userdel`/`groupdel`, which busybox does not provide (Alpine has `adduser`/`addgroup`/`deluser`/`delgroup`); the `shadow` package is not a dependency (installer/alpine/APKBUILD:30-44).  FileNotFoundError on a stock Alpine host.
Fix: Alpine branch using busybox adduser/addgroup, or depend on `shadow`.  Size S.

G-3. **macOS user creation reports success on failure** (W in matrix, but a correctness gap) -- src/sysmanage_agent/operations/user_account_operations.py:258-328: every `_run_dscl_command` result is discarded, so a failed `dscl create` still returns "User created successfully".  Fix: check each result.  Size S.

G-4. **change_hostname** -- all unprivileged Linux (Deb, RHEL, Fed, AL, SUSE, Arch): src/sysmanage_agent/operations/hostname_operations.py:111 (`sudo hostnamectl set-hostname`), :131 (`sudo tee /etc/hostname`), :149 (`sudo hostname`) -- none of these is in installer/{ubuntu,centos,opensuse,arch}/sysmanage-agent.sudoers, and `sudo` is run without `-n`, so it fails ("a terminal is required").
Fix: sudoers rules `hostnamectl set-hostname *` (validated name) or a helper.  Size S.

G-5. **change_hostname on FreeBSD / NetBSD** -- hostname_operations.py:258 (`sudo hostname`; FreeBSD sudoers grants `sysrc *` and `sed` but not `hostname`, so it fails before reaching sysrc), :311 and :323 (`sudo hostname`, `sudo tee /etc/myname`; installer/netbsd/sysmanage_agent.sudoers grants neither).  Fix: sudoers rules.  Size S.

G-6. **change_hostname on OpenBSD** -- hostname_operations.py:311,323 hard-code `sudo`; OpenBSD has no sudo (the agent runs as root there).  Fails "sudo: not found" -- the same bug fixed for reboot in system_control.py:34-47.
Fix: drop the prefix when euid == 0, `doas -n` otherwise (reuse `_shutdown_command`'s logic).  Size S.

G-7. **change_hostname on Alpine** -- hostname_operations.py:111,131,149 hard-code `sudo`, and sudo is not a dependency of the Alpine package (installer/alpine/APKBUILD:30-44); the agent is root, so the prefix is only harmful.  Fix: same root check as G-6.  Size S.

G-8. **kill_process** -- Deb, RHEL, Fed, AL, SUSE, Arch, FreeBSD, NetBSD: src/sysmanage_agent/collection/process_collection.py:154-205 signals in-process with psutil (`proc.kill()` :190 / `proc.terminate()` :192); an unprivileged agent gets AccessDenied for every process not its own.  No sudoers rule for kill on Linux/NetBSD (FreeBSD only `pkill -x clamd`).
Fix: `sudo -n /bin/kill -s TERM|KILL <pid>` with a numeric-pid sudoers rule (or a helper).  Size M.

G-9. **resync_clock** -- Deb, RHEL, Fed, AL, SUSE, Arch, FreeBSD, NetBSD: src/sysmanage_agent/operations/clock_resync.py:55-59 `_privileged()` is euid == 0 only, :165-167 returns `not_privileged`.  Honest, but the feature is dead on 8 builds -- even where the needed step is already granted (`systemctl restart systemd-timesyncd` is in every Linux sudoers).
Fix: run the plan with `sudo -n` and add rules for `chronyc makestep`, `chronyd -q *`, `ntpdate -b -u *`, `rdate -ncv *`, `service ntpd restart`.  Size M.

G-10. **service_control on FreeBSD / NetBSD** -- src/sysmanage_agent/core/agent_utils.py:847-867 (`_bsd_service_control_action`) runs `service <svc> <action>` / `sysrc <svc>_enable=` (FreeBSD) and `/etc/rc.d/<svc> <action>` (NetBSD) with `run_command_async(cmd)` -- no sudo (contrast :773 which uses `escalate_service_cmd`).  NetBSD enable/disable writes /etc/rc.conf and copies into /etc/rc.d in-process (src/sysmanage_agent/core/bsd_service_control.py:96-148, write at :114) which needs root.  The sudoers files already grant `/usr/sbin/service`, `/usr/sbin/sysrc *` (FreeBSD) and `/etc/rc.d/* start|stop|restart|status` (NetBSD) -- unused.  Every deployment plan service step (AV, firewall, observability) therefore fails on these two.
Fix: `escalate_service_cmd()` on the BSD argv; NetBSD enable/disable via `sudo -n install` of a staged rc.conf (install is granted) or a `sed` rule.  Size S (FreeBSD) / M (NetBSD).

G-11. **service_control restart on Windows** -- src/sysmanage_agent/core/agent_utils.py:841: `"restart": ["stop", service]` with the comment "caller should issue stop+start"; no caller does, so a restart STOPS the service and reports success.  Fix: issue `sc stop` then `sc start` (waiting for STOPPED), or `Restart-Service`.  Size S.

G-12. **get_service_status** -- Alpine, FreeBSD, OpenBSD, NetBSD, macOS, Windows x64/ARM64: src/sysmanage_agent/core/agent_utils.py:930-955 only knows `systemctl is-active`; elsewhere every service is `{"success": False, "error": "systemctl not found"}`.
Fix: mirror `_build_service_control_cmd` -- `rc-service <s> status`, `service <s> status`, `rcctl check <s>`, `/etc/rc.d/<s> status`, `launchctl print system/<s>`, `sc query <s>`.  Size M.

G-13. **restart_service (legacy command)** -- every non-systemd platform: src/sysmanage_agent/operations/system_control.py:233-249 hard-codes `sudo systemctl restart <svc>`.  Fails on Alpine (no systemctl, maybe no sudo), the BSDs, macOS and Windows.  Fix: route through `_process_service_control_action(..., "restart", ...)`.  Size S.

G-14. **deploy_files to root-owned paths on FreeBSD / NetBSD** -- src/sysmanage_agent/operations/generic_deployment.py:456-477 (`_write_via_sudo`) runs `sudo -n install -D -m ... -o ... -g ... -- staged dest`.  `-D` is GNU's "create parents"; BSD install(1) defines `-D destdir` (takes an argument), so `-m` is swallowed as the destdir and the copy fails.  Any plan file outside the agent's own dirs (an AV config under /usr/local/etc, an rc.conf.d fragment) fails on the two unprivileged BSDs.  (OpenBSD and macOS run as root and write directly, so they never reach this path.)
Fix: `install -d` the parent first, then `install` without `-D`, when platform.system() is a BSD.  Size S.  Unverified on a lab host (see U-1).

G-15. **apply_deployment_plan on FreeBSD / NetBSD** -- inherits G-10 (service steps) and G-14 (file steps): src/sysmanage_agent/operations/generic_deployment_plan.py:662 routes service steps to `_handle_service_control`.  Fixed by G-10 + G-14.

G-16. **apply_config_profile** -- Deb, RHEL, Fed, AL, SUSE, Arch, FreeBSD, NetBSD: src/sysmanage_agent/operations/config_mgmt_operations.py:289-320 runs `ansible-playbook -c local` as the agent's own user with no become; a desired-state profile that manages packages, services or files under /etc fails, and a profile with `become: true` is refused by the sudoers allowlist (ansible's become runs `sudo ... /bin/sh -c 'echo BECOME-SUCCESS...; python3 ...'`).  Works on the root builds and on Windows (dsc.exe is vendored for both arches, installer/windows/build-msi.ps1:316-329).
Fix: needs a design decision -- a root-owned helper that runs the server-signed profile, or a sudoers rule for ansible-playbook (equivalent to root).  Size L.

G-17. **execute_script with bash/zsh on the BSDs** -- src/sysmanage_agent/operations/script_operations.py:142: `argv = [f"/bin/{shell}", script_path]`.  bash is /usr/local/bin/bash (FreeBSD, OpenBSD) or /usr/pkg/bin/bash (NetBSD), zsh likewise; `/bin/bash` does not exist, and `bash` is the default shell_type (:78).  OpenBSD's ksh/sh work; FreeBSD/NetBSD sh works.
Fix: `shutil.which(shell)` (falling back to /bin/<shell>).  Size S.

G-18. **check_reboot_status on Alpine** -- src/sysmanage_agent/collection/update_detection_base.py:186-206 relies on /var/run/reboot-required (Debian only) and `kernel_state.newer_kernel()`; src/sysmanage_agent/collection/kernel_state.py:50-66 reads `/boot/vmlinuz-<release>` and `/usr/lib/modules/<release>/vmlinuz`, but Alpine installs `/boot/vmlinuz-lts` (no release) and modules under /lib/modules, so a kernel upgrade never reports "reboot required".  Fix: Alpine branch (compare `/lib/modules/*` with `uname -r`).  Size S.

G-19. **fips_enable / fips_disable on RHEL family, Fedora, AL2023** -- src/sysmanage_agent/operations/system_control.py:127-128 runs `sudo fips-mode-setup --enable|--disable`; installer/centos/sysmanage-agent.sudoers has no fips-mode-setup rule (nor opensuse/arch), so sudo fails.  In addition RHEL 10 removed `fips-mode-setup` (FIPS is set at install time / `fips=1` boot argument), and recent Fedora dropped it too (see U-6).
Fix: sudoers rule on EL9/AL2023; on EL10/Fedora a `grubby --update-kernel=ALL --args=fips=1` + crypto-policy path.  Size M.

G-20. **fips on SLES** -- system_control.py:136-140 returns "Unsupported FIPS method" for anything but ubuntu-pro / rhel / windows; SLES supports FIPS (patterns-base-fips + `fips=1`).  Fix: a `sles` method.  Size M.

G-21. **ensure_swap on Fedora (btrfs default) and FreeBSD on ZFS (installer default)** -- src/sysmanage_agent/operations/swap_file.py:49-53 (`SUPPORTED_FS`: ext*/xfs, ufs, ffs) and :114-146 refuse btrfs and ZFS.  Fedora Workstation/Server default to btrfs for / and /home; FreeBSD's bsdinstall recommends "Auto (ZFS)".  Both can hold swap: btrfs >= 5.0 via `btrfs filesystem mkswapfile`, ZFS via a zvol (`zfs create -V ... -o org.freebsd:swap=on`).  The refusal is clean ("add swap by hand") but the antivirus memory floor is unreachable there.  Size M.

G-22. **sync_custom_metrics on Windows** -- src/sysmanage_agent/operations/custom_metrics_operations.py:59 allows only `sh`, `bash`, `python3`; :259 `shutil.which(interpreter)`.  A stock Windows host has no sh/bash, and `python3` is either absent or the Microsoft Store alias stub; the agent's own bundled interpreter is not used.  The module docstring (:36-39) claims "python3 works everywhere".  No PowerShell option.
Fix: map `python3` to `sys.executable`; add `powershell`.  Size S.

G-23. **collect_diagnostics on non-Linux and Alpine** -- src/sysmanage_agent/diagnostics/diagnostic_collector.py:303,770 (`journalctl`, absent on Alpine/BSD/macOS/Windows), :565,574 (`ps aux --sort=...`, GNU-only: fails on BSD, macOS and busybox), :587 (`free -h`, absent on BSD/macOS), :404 (network config only from Debian/RHEL paths -- misses SUSE /etc/sysconfig/network, NetworkManager, netplan, BSD rc.conf); on Windows `_collect_error_logs` (:763-792) has no Windows branch and runs journalctl/dmesg.  The command "succeeds" with empty sections.  (On Debian/Ubuntu unprivileged `dmesg` is empty too: kernel.dmesg_restrict=1.)
Fix: per-OS command tables.  Size M.

G-24. **Child-host listing on Windows** -- src/sysmanage_agent/communication/child_host_reporter.py:339-352 runs `["sh", "-c", _LISTING_SHELL]` on every OS, including Windows (allowed at :357), which has no sh; FileNotFoundError -> "" -> WSL instances are never reported.  Hyper-V VMs are not listed at all.
Fix: Windows branch that runs `wsl --list --verbose` (and `Get-VM`) directly.  Size S (WSL) / M (Hyper-V).

G-25. **Child-host listing on FreeBSD / OpenBSD** -- child_host_reporter.py:71 `sudo vm list` (no sudoers rule for vm-bhyve on FreeBSD, and no `-n`), :81 `sudo vmctl status` (OpenBSD has no sudo; the agent is root there).  bhyve / vmm guests never appear.
Fix: drop sudo when root, `doas -n` otherwise; FreeBSD sudoers `vm list`.  Size S.

G-26. **Child hosts on macOS / NetBSD (and Hyper-V)** -- child_host_reporter.py:357 returns early unless windows/linux/openbsd/freebsd; there is no hypervisor support for macOS (Virtualization.framework/UTM, Parallels, VMware Fusion, VirtualBox) or NetBSD (NVMM + qemu, Xen), nor for Hyper-V on Windows.  Size L each.

G-27. **Child-host lifecycle on FreeBSD (engine plans)** -- the Pro+ bhyve plans run `vm`, `bhyvectl`, `kldload vmm`, `sysrc vm_enable` with `sudo: true` (generic_deployment_plan.py:410-411 prefixes `sudo -n`); installer/freebsd/sysmanage-agent.sudoers grants `sysrc *` but no `vm`, `bhyvectl`, `kldload`, `zfs create` outside the backup regexes.  (Unverified against the engine's exact argv: U-3.)  Size S-M (sudoers).

G-28. **Flatpak: every mutating or host-observing command** -- the sandbox runs as the desktop user with its own PID namespace, its own /run, no sudo and no host /etc (installer/flatpak/org.sysmanage.Agent.yaml:9-30).  execute_shell / execute_script / execute_command_sequence / deploy_files / apply_deployment_plan act on the sandbox, not the host; service control, reboot, users, hostname, kill, resync, swap, FIPS, Ubuntu Pro cannot reach the host; collect_processes sees only the sandbox; check_reboot_status cannot see /boot or the host's /var/run.  Only update_agent is Flatpak-aware (system_control.py:433-445).
Fix: either declare Flatpak a monitoring-only build and suppress these commands in the capability report (S), or use `flatpak-spawn --host` with a host-side helper (L, and against Flatpak's model).

G-29. **Strict snap: every mutating command** -- installer/ubuntu-snap-strict/snapcraft.yaml:3-15 says read-only by design and plugs only network/system-observe/hardware-observe/mount-observe/log-observe (:40-46): no shutdown, no process-control, no system-files.  Reboot, service control, users, hostname, kill, swap, deploy, plans all fail at the confinement boundary.  Fix: suppress in capabilities (S).

G-30. **Privilege parity of operator code** (W in the matrix by design, listed so it is decided, not missed) -- execute_shell (system_control.py:58-108), execute_script (script_operations.py:113-160) and plan commands without `sudo: true` run as root on Alpine, OpenBSD, macOS, Windows and the classic snap, but as `sysmanage-agent` on the eight unprivileged builds.  The same "Run script" that edits /etc works on a Mac and fails on Ubuntu.  Decide: document it, or offer a "run as root" option backed by a helper.  Size M-L.


### C. Periodic collectors (C-n in the summary)

1. **Agent log timestamps: local time labeled UTC, on every platform.**
   `main.py:312-314` builds `UTCTimestampFormatter("[%(asctime)s UTC] %(levelname)s: %(message)s")`.
   `%(asctime)s` uses `logging.Formatter.converter = time.localtime`, so each
   line reads `[<real UTC> UTC] [<local time> UTC] LEVEL: ...`
   (`utils/logging_formatter.py:23-34` adds the real UTC prefix). Seen on
   OpenBSD (t480) because it is not on UTC; any host whose zone is not UTC has
   it. The roadmap's "OpenBSD agent log labels local time as UTC" is this.
   Same pattern in `main.py:241-249` (discovery). Fix: drop `%(asctime)s` from
   the format (the formatter already prefixes UTC) or set
   `formatter.converter = time.gmtime`. **S**

2. **Storage inventory on OpenBSD and NetBSD: every disklabel partition node
   reported as a zero-size physical disk.** `collection/hardware_collector_bsd.py:346-376`:
   `_add_physical_bsd_devices` globs `/dev/wd*` and `/dev/sd*`; the "is this a
   partition" test at `:374` only knows the FreeBSD `p`/`s` suffixes, so
   `/dev/wd0a` ... `/dev/wd0p` (and wd1..wd3) each pass as a whole disk
   (OpenBSD `sd0a` happens to be deduplicated only because "sd" contains "s").
   Size comes from `/usr/sbin/diskinfo` (`:392`), which is FreeBSD-only, and
   `os.stat` of a block node is 0, so each entry is 0 bytes "physical". This is
   the ~80 zero-size `/dev/wdNx` entries on t480. NetBSD has the same flood
   and also misses its NVMe and wedge devices (`ld*`, `dk*` not globbed).
   Fix: per-OS whole-disk enumeration (`sysctl -n hw.disknames` on OpenBSD,
   `sysctl -n hw.disknames` / `kern.drivers` on NetBSD), sizes from
   `disklabel`/`dkctl` (OpenBSD root has it; NetBSD needs a rule) or skip the
   glob there. **M**

3. **Storage inventory on FreeBSD: NVMe disks on FreeBSD 14+ missing, and
   whole-disk sizes "Unknown" unprivileged.** Same function,
   `hardware_collector_bsd.py:353-358` globs `/dev/nvd*` but FreeBSD 14+ names
   NVMe namespaces `nda*` by default. `diskinfo /dev/ada0` (`:392-405`) needs
   read access to the disk node (operator group); the packaged agent runs as
   `sysmanage-agent`, so sizes come back 0 / "Unknown". Fix: add `nda*`; read
   sizes from `sysctl kern.geom.conftxt` or `geom disk list` (unprivileged,
   already used by `hardware_health_bsd.py:142`). **S**

4. **Hardware identity on NetBSD unreadable.** `collection/hardware_identity.py:280-287`
   reads `machdep.dmi.system-uuid` / `-serial` / `board-serial`, which the
   module's own header (`:16-19`) says are root-only on NetBSD; only the Linux
   leg has a `sudo -n` fallback (`:220-252`), and the NetBSD sudoers
   (`installer/netbsd/sysmanage_agent.sudoers`) has no `sysctl` rule. The agent
   runs as `sysmanage-agent`, so NetBSD hosts report the identity as
   unprivileged and cannot be grouped by machine. Fix: `sudo -n /sbin/sysctl -n
   machdep.dmi.system-uuid` (and the two serials) with exact sudoers lines.
   **S**

5. **Roles on Alpine: no apk support.** `collection/role_detection_package_managers.py:68-84`
   tries dpkg, rpm, pacman, snap only; Alpine (apk) returns no packages, so no
   role is ever detected (only the virtualization roles in
   `role_detection.py:293-330`, which are Linux LXD/KVM). Fix: `apk info -v`
   parser. **S**

6. **Roles on OpenBSD and on NetBSD without pkgin.** `role_detection_package_managers.py:93-100`:
   NetBSD needs `pkgin` (not in base; `pkg_info` is), and the "FreeBSD/OpenBSD"
   branch calls `pkg info` (`:309-345`); OpenBSD has no `pkg` binary
   (`pkg_info`), so OpenBSD roles are always empty except the vmm role. Fix:
   use `pkg_info -a` / `pkg_info` on OpenBSD and NetBSD. **S**

7. **kill_process on every unprivileged agent.** `collection/process_collection.py:154-205`
   (via `communication/data_collector.py:326-350`) calls `psutil.Process(pid).terminate()/kill()`
   as the agent's own user. On Deb/Ubuntu, RHEL, Fedora, AL2023, SUSE, Arch,
   FreeBSD and NetBSD that is `sysmanage-agent`, so any process the operator
   picks from the list (all owned by other users) returns "Access denied
   terminating PID" (`:199-203`). No sudoers file grants `kill`
   (only FreeBSD's `/bin/pkill -x clamd`). Fix: `sudo -n /bin/kill -TERM|-KILL <pid>`
   fallback on AccessDenied, with sudoers lines (pid validated numeric), or a
   tiny root helper; doas on OpenBSD is not needed (root). **S-M**

8. **Antivirus detection depends on the `which` binary.**
   `collection/antivirus_collection.py:158-165, 309-315, 377-383` (also
   `commercial_antivirus_collection.py:326`, `update_detection.py:252`,
   `operations/lxd_firewall_helper.py:34`) run `which clamscan` etc. `which` is
   not in Arch's `base` and the AUR PKGBUILD does not depend on it
   (`packaging/aur/PKGBUILD:35-52`); minimal Fedora/RHEL images also lack it.
   Without it ClamAV/rkhunter/chkrootkit report as not installed. Fix:
   `shutil.which` (the malware scanner already does, `malware_scan.py:98-102`).
   **S**

9. **Firewall status: iptables / nftables read unprivileged.**
   `operations/firewall_collector.py:166-209` runs `iptables -L -n` and
   `nft list ruleset` without sudo; both need root (CAP_NET_ADMIN), so on an
   unprivileged agent they fail and the collector falls through to
   `_empty_status()` (`:83-92, :94-109`), which the server reads as "no
   firewall". Affects Debian (nftables by default, no ufw), AL2023 (nftables /
   iptables, no firewalld by default), Arch, and any RHEL/Fedora/SUSE host
   without firewalld. ufw (`:29-39`) and firewalld (sudoers has
   `firewall-cmd *`) are fine or unverified (see ?). Fix: `sudo -n` exact
   read-only forms (`/usr/sbin/nft -j list ruleset`, `iptables -S`,
   `ip6tables -S`) plus sudoers lines. **S**

10. **Firewall status: pf / ipfw / npf read unprivileged on FreeBSD and NetBSD.**
    `firewall_collector.py:431-458` (`pfctl -s info`), `:460-487` (`ipfw show`),
    `:376-403` (`npfctl show`) and `firewall_bsd_parsers.py:191` (`pfctl -s
    rules`) run without sudo. `/dev/pf` and the ipfw/npf controls are root-only;
    FreeBSD and NetBSD agents run as `sysmanage-agent`. The sudoers already
    allow `/sbin/pfctl *`, `/sbin/ipfw *` (FreeBSD) and `/usr/sbin/npfctl *`,
    `/sbin/pfctl *` (NetBSD) but the collector never uses them, so these hosts
    always report "no firewall". Fix: prefix with `sudo -n` when not root. **S**

11. **Firewall status on macOS ignores the Application Firewall.**
    `firewall_collector.py:310-354` reads only `pfctl -s info`. pf is off by
    default on macOS; the firewall users turn on in System Settings is the
    Application Firewall (`/usr/libexec/ApplicationFirewall/socketfilterfw
    --getglobalstate`), never read. A Mac with its firewall on reports
    "disabled". Fix: read socketfilterfw (global state, stealth mode, app
    rules) and report it as the primary firewall. **S**

12. **Graylog status on macOS: refused.** `collection/graylog_collector.py:53-63`
    has no Darwin branch ("Graylog detection not supported on platform") and
    returns "not attached". macOS has `/etc/syslog.conf` / `/etc/asl.conf`
    forwarding and a Graylog Sidecar build. Fix: reuse `_detect_bsd_syslog`
    plus sidecar config check. **S**

13. **Graylog status on Alpine: always "not attached".**
    `graylog_collector.py:79-103` requires `systemctl is-active rsyslog` /
    `syslog-ng` (`:364-383`); Alpine (OpenRC) has no systemctl, so a host
    forwarding to Graylog is reported unattached. Fix: fall back to
    `rc-service <name> status` / parse the config regardless of service state.
    **S**

14. **Time sync on Alpine: busybox ntpd and OpenNTPD not recognized.**
    `collection/time_service.py:269-283` (`_linux`) knows chrony, ntpd (ntpq)
    and timesyncd (`timedatectl`). Alpine has no systemd; `setup-ntp` offers
    busybox ntpd, OpenNTPD or chrony. Busybox/OpenNTPD hosts report service
    NONE (`ntpctl` is only tried in the OpenBSD reader, `:285-291`). Fix: try
    `ntpctl -s status` in `_linux`, detect busybox ntpd via `rc-service ntpd
    status` / process. **S**

15. **Hardware health on FreeBSD: root-only reads, no escalation.**
    `collection/hardware_health.py:504-511` wraps the runner in
    `privileged_runner` (sudo -n) for Linux only. On FreeBSD
    (`hardware_health_bsd.py:94-120` `nvmecontrol logpage`, `:137-158`
    smartctl, and the vendor CLIs via `hardware_health_vendor.py`, e.g.
    storcli at `:401-426`) the agent is `sysmanage-agent`, so NVMe/SMART logs
    and RAID controllers come back unreadable. FreeBSD sudoers has no
    smartctl/nvmecontrol rule (Linux sudoers have 243 smartctl lines).
    Fix: extend `privileged_runner` to FreeBSD with exact rules
    (`nvmecontrol logpage -p 2 nvmeN`, `smartctl -j -H -A /dev/adaN|daN|ndaN`).
    **M**

16. **Hardware health on NetBSD: bioctl / raidctl unprivileged.**
    `hardware_health_bsd_raid.py:550-557` (`collect_netbsd`) runs `bioctl` and
    `raidctl -s`, both root; NetBSD agent is unprivileged and the NetBSD sudoers
    has no rule for them. RAID volumes are never judged (envstat works). Fix:
    sudo -n with exact rules. **S**

17. **Hardware events: off or partial on every unprivileged agent; no source
    on macOS, OpenBSD, NetBSD.** `collection/hardware_events.py:589-598`
    (`source_for`) has sources for Linux, FreeBSD, Windows only (module header
    `:27-28`). `communication/hardware_event_loop.py:79-86` gates on
    `is_running_privileged()`, which is True with a sudoers file
    (`core/agent_privileges.py:42-60`), so the loop then opens `/dev/kmsg`
    as `sysmanage-agent` (`hardware_events.py:390-412`): that fails where
    `kernel.dmesg_restrict=1` (Debian, Ubuntu, Arch kernels set it), and the
    journal leg (`:371-380, :473-500`, `journalctl -f -t smartd ...`) sees no
    system units because the agent user is in neither `systemd-journal` nor
    `adm` (users created at `installer/ubuntu/debian/postinst:9`,
    `installer/centos/sysmanage-agent.spec:182`,
    `installer/arch/sysmanage-agent.sysusers`, no supplementary groups).
    So: Deb/Ubuntu/Arch no events at all; RHEL/Fedora/AL2023/SUSE kernel leg
    only (if dmesg_restrict=0), smartd/zed/mdadm journal leg dead; macOS /
    OpenBSD / NetBSD periodic only. Fix: add the agent user to
    `systemd-journal`, read kernel messages through the journal (`journalctl
    -k -f`, which `systemd-journal` membership allows) instead of `/dev/kmsg`;
    macOS `log stream --predicate`, OpenBSD/NetBSD tail `/var/log/messages`
    (readable as root on OpenBSD; NetBSD needs group `wheel`/a rule). **M**

18. **Compliance evidence on Alpine: services section never collected.**
    `collection/compliance_evidence.py:301-305` returns ABSENT ("not systemd
    (OpenRC, runit): not collected yet") when there is no systemctl; every
    service rule on Alpine scores "not collected". Fix: `rc-update show -v`
    parser. **S**

19. **Reboot required on Alpine: never detected from the kernel.**
    `collection/kernel_state.py:44-62` reads `/boot/vmlinuz-<release>` and
    `/usr/lib/modules/<release>/vmlinuz`; Alpine installs `/boot/vmlinuz-lts`
    (flavor, not release), which `_RELEASE` (`:23`) rejects, and Alpine has no
    `/var/run/reboot-required`. `update_detection_base.py:186-205` then only
    counts pending updates named "kernel"/"linux-image", which Alpine's
    `linux-lts`/`linux-virt` do not match. After an apk kernel upgrade the host
    never says it needs a reboot. Fix: compare `uname -r` with the version in
    `/lib/modules/*` (Alpine keeps the new one only) or with `apk info -v
    linux-lts`. **S**

20. **Package manager health: SUSE, Alpine, Arch, OpenBSD, NetBSD unchecked.**
    `collection/package_manager_health.py:64-76` knows dpkg, dnf, FreeBSD pkg;
    `communication/data_collector_senders.py:477-479` sends nothing when there
    is no manager. zypper/rpm locks, apk, pacman (`/var/lib/pacman/db.lck`),
    pkg_add half-installs are never reported, and boot safety
    (`boot_safety.with_reboot_safety`) rides on this message, so those hosts
    get no reboot-safety signal either. Overlaps with part A
    (repair_package_manager). Fix: probes for zypper (`zypper verify -D`),
    pacman (`pacman -Dk`), apk (`apk audit`/`apk fix -n`), pkg_add. **M**

21. **Facts: listening_ports not served on FreeBSD and NetBSD.**
    `collection/fact_native.py:691-711` (`can_enumerate_sockets`) serves the
    table only to root outside Linux; FreeBSD and NetBSD agents are
    unprivileged, so the table is reported `insufficient_privilege` (honestly,
    `fact_native.py:912-918`). Query packs about open ports cannot run there.
    Fix: `sudo -n sockstat -46l` (FreeBSD) / `sockstat -l` or `netstat -an`
    (NetBSD) fallback with a sudoers line. **S**

22. **Facts: sysmanage_process_packages has no owner lookup on Alpine, Arch,
    Windows.** `collection/fact_process_packages.py:96-117` (`resolve_owners`):
    Linux tries dpkg, then rpm, then snap; Alpine (apk) and Arch (pacman) get
    no manager (manager None), Windows falls to `return {}, None`. "Which
    package runs this process" answers nothing there. Fix: `apk info -W` /
    `pacman -Qo` (both unprivileged), Windows: match the image path against
    the uninstall registry `InstallLocation`. **S (Linux) / M (Windows)**

23. **Quarantine / restore on every unprivileged agent.**
    `collection/malware_quarantine.py:129-190, 192-220` moves the file with
    `os.replace` as the agent's own user into `$HOME/.sysmanage-agent/quarantine`
    (`:50-56`). The scan itself runs through the root helper
    (`malware_scan.py:327-352`, `/usr/sbin/sysmanage-malware-scan`) and sees
    root-owned files, but quarantine has no privileged path, so on Deb/Ubuntu,
    RHEL, Fedora, AL2023, SUSE, Arch, FreeBSD, NetBSD almost every finding
    outside the agent's own files fails with `permission_denied`; restore
    cannot chown back either (`:228-231`). Fix: add `quarantine` / `restore`
    kinds to the root helper (it already validates input), with the store in
    a root-owned directory. **M**

24. **Passive network discovery (ARP/ND capture) on FreeBSD and NetBSD:
    not root.** `collection/network_discovery_collection.py:545-560` needs
    root to open BPF outside Linux; FreeBSD/NetBSD agents are unprivileged, so
    `arp_listen` / `nd_listen` are reported `unavailable:not_root` (`:530-533`)
    and only mDNS/SSDP and the neighbor cache work. Linux solved this with
    `AmbientCapabilities=CAP_NET_RAW`. Fix: give the agent read access to
    `/dev/bpf*` via a devfs ruleset (FreeBSD `devfs.rules`, group
    `sysmanage-agent`) / NetBSD group on `/dev/bpf`. **S-M**

25. **Passive network discovery on Windows: no raw capture.**
    `network_discovery_collection.py:76` `_CAPTURE_SYSTEMS` excludes Windows;
    reported `unavailable:unsupported_platform` (`:532`). Windows hosts get
    mDNS/SSDP and `arp -a` only. Fix: SIO_RCVALL raw socket (IP only, no ARP)
    or optional Npcap; or document. **M/L** (could be listed as "written down")

26. **Custom metrics on Windows: no usable interpreter.**
    `operations/custom_metrics_operations.py:59` allows only `sh`, `bash`,
    `python3`; `:259` resolves with `shutil.which`. Windows has no sh/bash, and
    `python3` on PATH is the Microsoft Store alias stub (or nothing): the
    agent's bundled Python is not on PATH. Every custom metric on Windows
    yields "interpreter not available". Fix: map `python3` to
    `sys.executable`, allow `powershell`. **S**

27. **collect_diagnostics: Linux-only commands on BSD, macOS and Alpine.**
    `diagnostics/diagnostic_collector.py:294-324` (`journalctl`, `dmesg`,
    `/var/log/auth.log|secure`), `:400-421` (`/etc/network/interfaces`,
    `ifcfg-*`), `:517-540` (`ip addr`, `ip route`, `ss -tulpn`), `:558-600`
    (`ps aux --sort=-%cpu`, `free -h`). On FreeBSD/OpenBSD/NetBSD/macOS most
    of these do not exist (no journalctl, ip, ss, free, GNU ps `--sort`;
    OpenBSD log is `/var/log/authlog`); on Alpine busybox `ps` rejects
    `--sort` and there is no journalctl. Sections come back empty with
    success. Fix: per-OS command sets (`ifconfig -a`, `netstat -rn`,
    `sockstat`/`netstat -an`, `top -b`/`ps -axo ... | sort`, `vmstat`,
    `/var/log/messages`, macOS `log show`). **M**

28. **Strict snap: collectors run blind.** The strict snap
    (`installer/ubuntu-snap-strict/snapcraft.yaml:37-46`) plugs only network,
    network-bind, system-observe, hardware-observe, mount-observe,
    log-observe. It sees core22's `/usr`, not the host's, so host tools
    (ufw, nft, firewall-cmd, clamscan, rkhunter, dpkg-query for roles,
    smartctl, chronyc, syslog configs under app paths) are absent or denied;
    no `process-control` (kill_process), no `firewall-control`/observe, no
    `network-observe`/`network-control` (AF_PACKET capture), writes outside
    `$SNAP_DATA` denied (quarantine). Rows marked GAP in the snap column.
    Fix: either document the strict snap as "inventory only" and have it
    report the affected commands as unavailable (see section 4), or add
    the observe interfaces (firewall-control is not auto-connected). **M**

29. **Flatpak: the agent inventories the sandbox, not the host.** The
    Flatpak (`installer/flatpak/org.sysmanage.Agent.yaml:9-30`) runs as the
    desktop user in its own PID and mount namespace with the
    freedesktop 25.08 runtime as `/usr` and `/etc`
    (manifest comment `:14-15`: "/proc and /etc are reserved by Flatpak").
    Consequences: `os_version_update` reads the runtime's `/etc/os-release`
    ("Freedesktop SDK"), not the host's (`os_info_collection.py:676-725`,
    host copy is `/run/host/os-release`); users/groups are the synthesized
    sandbox passwd; processes are the sandbox's PID namespace only; host
    certificates, firewall, roles, AV, time, compliance, Graylog are
    invisible; no root, no sudo, so identity, hardware health, quarantine,
    kill are impossible. Fix: decide what the Flatpak is for. Minimum: read
    `/run/host/os-release`, mark every host-introspection collector and
    command unavailable with a reason code, document "Flatpak = connectivity
    and self-update only". **M**


### D. Backups, cloud backup, off-site copy (D-n in the summary)

1. **Encrypted restore / browse on macOS** -- backup/key_files.py:219-221 sends every non-Linux
   system to `_install_bsd`, whose `ramfs_mount_argvs` (key_files.py:158-173) knows only
   FreeBSD, NetBSD and OpenBSD and raises `KeyFetchError("This operating system has no RAM
   file system for backup keys")` for Darwin. Any `backup_restore`, list, status, diff or
   verify with `needs_key: true` (operations/backup_operations.py:752 and :800 via
   backup/keys_mixin.py:28-32) is refused `key_unavailable`. The same path serves
   `transfer` (backup/transfer_mixin.py:117). Fix: a Darwin branch, a RAM disk
   (`hdiutil attach -nomount ram://N` + `newfs_hfs` + `mount`) or, more simply, a
   root-only 0700 directory with the key unlinked straight after restate opens it. Size M.
2. **Encrypted restore / browse on Windows x64 and ARM64** -- same code path
   (key_files.py:219-221): `_install_bsd` runs `["mount"]` (no such program on Windows;
   OSError -> refusal `install_failed`) and would then raise from key_files.py:171-173.
   Proxy hosts' repositories are encrypted to the policy key (`encrypt_to`,
   backup_operations.py:848-850), so this hits every encrypted Windows restore. Fix: a
   Windows branch that writes the key with windows_backup.write_file into a
   SYSTEM/Administrators-only ProgramData directory (protect(), windows_backup.py:127) and
   removes it after the run. Size M.
3. **Encrypted restore / browse on NetBSD (packaged, non-root agent)** -- key_files.py:208
   runs `sudo -n tee /var/run/sysmanage-agent/backup-keys/<run>-<n>.key`;
   installer/netbsd/sysmanage_agent.sudoers has no tee rule at all (only mount_tmpfs, line
   157), while FreeBSD has one (installer/freebsd/sysmanage-agent.sudoers:178). Refused
   `key_unavailable`. Fix: copy FreeBSD's tee/chmod/rm key rules (lines 177-180) into the
   NetBSD sudoers. Size S.
4. **equip_backup on Amazon Linux 2023** -- backup/equip.py:126-146: `ID=amzn` matches no
   branch, so `target()` is None and equip is refused `unsupported` (reported
   `wrong_platform`). restate publishes EL9 rpms (equip_release.py:131) that AL2023 (glibc
   2.34, dnf) can very likely take. Fix: map `amzn` 2023 to `release.EL` "9" after a lab
   test, or have restate publish an `.amzn2023` rpm. Size S (agent) + lab proof.
5. **equip_backup on Arch** -- equip.py:126-146: `ID=arch` has no branch; restate publishes
   nothing for Arch (no PKGBUILD in ~/dev/restate/packaging). Fix: restate AUR package or
   a release tarball, plus an Arch target (pacman `-U`) in equip.py and equip_release.py.
   Size M (two repos).
6. **equip_backup on openSUSE Leap 15 / SLES 15** -- equip.py:140 accepts major "16" only
   (`SUSE_LEAP_IDS and major == "16"`); Leap 15.6 / SLES 15 SP6 hosts are refused. Fix:
   restate builds an `opensuseleap15.6` rpm and equip accepts major 15. Size M (restate
   build) + S (agent).
7. **equip_backup on Ubuntu interim releases** -- equip.py:130: only 22.04, 24.04, 26.04
   (`UBUNTU_RELEASES`, equip.py:89); a 25.10 host is refused. Fix: accept any VERSION_ID the
   PPA publishes for, or fall back to the Debian 13 release .deb. Size S.
8. **equip_backup on BSD arm64 (FreeBSD, OpenBSD, NetBSD aarch64)** -- equip.py:96 and :161:
   `BSD_MACHINES = ("amd64", "x86_64")`; restate's release builds BSD packages for amd64
   only (equip_release.py:8). Refused as `wrong_platform`. Fix: restate builds arm64 BSD
   packages; equip maps `arm64`/`aarch64`. Size M (restate CI) + S (agent).
9. **offsite_cloud_run on btrfs storage hosts** -- offsite_cloud/operations.py:97-102:
   runs only where `zfs` exists, else `no_zfs`; every module (offsite_cloud/datasets.py,
   upload.py:51) is `zfs send` / `zfs receive`. A btrfs storage host (supported for
   storage since Phase 24) gets no off-site copy. Fix: a btrfs leg with `btrfs send -p` /
   `btrfs receive` of the read-only seal snapshots. Size L.
10. **equip_backup on macOS without Homebrew** -- equip.py:164-172: macOS is equipped only
    when restate's .pkg receipt already exists (`PKG_RECEIPT`) or Homebrew is installed;
    otherwise `target()` returns None and equip says `unsupported`. restate's release has
    `restate-VERSION-macos-universal.pkg` (equip_release.py:135) that
    `install_steps(MACOS_PKG)` (equip_release.py:187) already installs. Fix: fall back to
    `Target(release.MACOS_PKG, ...)` when there is no Homebrew. Size S.
11. **restate-proxy not installed by equip on RHEL/EL, openSUSE (Leap 16, Tumbleweed) and
    Alpine storage hosts** -- equip_release.py:74 `PROXY_KINDS = (FREEBSD, DEBIAN)`, so
    `asset_names(... proxy=True)` adds no restate-proxy package for EL/LEAP/TUMBLEWEED/
    ALPINE although restate's release publishes `restate-proxy-$V-*.rpm` and the Alpine
    `.apk` (restate .github/workflows/release.yml:980, :1057). The air-gap path omits it too:
    equip.py:242-244 (zypper and apk steps drop `*extra`). Equip reports success and the
    storage configure for a proxy target then fails with no proxy. Fix: add EL, LEAP,
    TUMBLEWEED, ALPINE to PROXY_KINDS (the Tumbleweed pattern needs the same treatment) and
    `*extra` to the three local steps. Size S.
12. **restate-proxy service never started on an Alpine (OpenRC) storage host** --
    backup/proxy_mixin.py:313-374: `_run_proxy_as`, `_start_proxy_service` and
    `_stop_proxy_service` handle systemd and FreeBSD only; on Linux without systemd they do
    nothing, so a proxy target on Alpine is configured and nothing serves it. restate ships
    an OpenRC script (restate packaging/openrc/restate-proxy.initd + .confd). Fix: an OpenRC
    branch (`rc-update add restate-proxy`, `rc-service restate-proxy start|restart|stop`,
    run-as user through /etc/conf.d/restate-proxy). Size S-M.
13. **restate-proxy upgrade from the update scan on EL / openSUSE / Alpine** --
    collection/restate_release_updates.py lists `restate-proxy` as behind on any
    release-installed host, and `apply()` runs equip with `proxy=True`, but because of GAP
    11 no restate-proxy package is fetched for those kinds: the entry stays behind forever
    while the apply reports success. Fixed by GAP 11. Size S.
14. **drill_probe "service" probe assumes systemd** -- backup/drill_probe.py:58-61 runs only
    `systemctl is-active`; on a sandbox copy of an Alpine (OpenRC), FreeBSD, OpenBSD,
    NetBSD or Windows host every service probe fails. The "file" probe's privileged
    fallback (drill_probe.py:96) uses `sha256sum`, absent on OpenBSD (it has `sha256`).
    Only matters for OSes the 27.2 clone/drill flow can restore (see section 5). Fix: per-OS
    service check (rc-service status, service X onestatus, rcctl check, sc query) and
    `sha256 -q` on OpenBSD. Size S.
15. **cloud_drive_run on processors / BSDs without a pinned rclone** --
    cloud_backup/kind_tools.py:41-60: rclone zips are pinned for Linux x86_64 and aarch64
    and FreeBSD/OpenBSD/NetBSD x86_64 only. A Linux ppc64le/s390x/riscv64 or FreeBSD arm64
    storage host gets `wrong_platform` (kind_tools.py:161). rclone publishes freebsd-arm and
    linux-arm/ppc64le/s390x builds (unverified for freebsd-arm64). Fix: pin the extra zips.
    Size S.
16. **Stay-awake on Linux and BSD laptops** -- backup/stay_awake.py:107-112: holders exist
    for macOS (caffeinate) and Windows only; "servers do not idle-sleep". A Linux desktop
    (GNOME/KDE autosuspend) or an OpenBSD/FreeBSD laptop (apmd -z, power profiles) can sleep
    mid-run, the exact failure the module was written for (x13s, macbookair). Fix:
    `systemd-inhibit --what=idle:sleep --mode=block sleep infinity` (or the logind D-Bus
    Inhibit call) on systemd Linux; BSDs can be left documented. Size S.
17. **Backups in the Flatpak and the strict snap** -- the sandbox has no sudo, no host
    root, cannot run host `restate`, write /etc/restate, start `restate-job@` units or
    mount anything (installer/flatpak/org.sysmanage.Agent.yaml:9-30: network, /sys:ro,
    /var/log:ro, own config/data dirs only; installer/ubuntu-snap-strict/snapcraft.yaml:22,
    40-46). Every backup, equip, cloud and off-site command fails there. This cannot be
    "fixed" inside the sandbox; the gap is that it is not declared (section 4, item 1). Fix:
    declare these commands unavailable with an inapplicable `sandboxed` reason and say so in
    the docs. Size S.


### E. Installer and packaging gaps

See section 6 (E-1 to E-24).


## (4) Every NA, with its reason


### A. Packages and updates

| Row x platform | Reason | Code |
|---|---|---|
| Release upgrade (detect/apply, os_release_upgrade) x Arch | Arch is a rolling release; there is no release to upgrade to | `collection/update_detection_linux.py:256-262` (no Arch branch, correctly) |
| package_cleanup x Alpine | apk removes orphaned dependencies itself and keeps one kernel package (`linux-lts`), so there is nothing to clean; the capability is suppressed as `wrong_platform` | `operations/package_cleanup.py:185-193` |
| enable_package_manager x FreeBSD, OpenBSD, NetBSD | the handler enables Flatpak, Snap, Homebrew, Chocolatey or Scoop; none exists on the BSDs | `operations/package_manager_operations.py:130-136` |
| repair_package_manager / package_manager_health x macOS, Windows | no system package database a package run can leave half-configured (softwareupdate/MSI/winget are transactional per item); suppressed as `wrong_platform` | `collection/package_manager_health.py:215-222` |
| list/add/delete/enable/disable repositories x OpenBSD | OpenBSD packages come only from the one mirror in `/etc/installurl`; there are no third-party package repositories (listing returns an empty list; add returns "Unsupported operating system") | `operations/repository_operations.py:68-79`, `:149-171` |
| enable/disable repositories x macOS | Homebrew taps cannot be disabled, only added or removed (removal is GAP-A12) | `operations/repository_operations.py:300-302` |
| Package holds x OpenBSD, NetBSD | neither pkg_add nor pkgin has a hold/lock mechanism | `collection/package_holds.py` (no branch) |


### B. System control

- fips on Debian: Debian ships no FIPS-validated mode (Ubuntu's comes with Ubuntu Pro).  system_control.py:125-140.
- fips on openSUSE (Leap/Tumbleweed): no certified FIPS mode outside SLES.  Same lines.
- fips on Alpine, Arch, FreeBSD, OpenBSD, NetBSD: these OSes have no system-wide FIPS mode to switch.  Same lines.
- fips on macOS: corecrypto's validated modules are always in use; macOS has no FIPS mode switch.  Same lines.
- ubuntu_pro_* on every non-Ubuntu host: Ubuntu Pro is Canonical's Ubuntu subscription; the `pro` client exists only on Ubuntu.  Correctly suppressed: src/sysmanage_agent/core/capability_probes.py `_REQUIRED_DISTROS` (~:147-152) and `_REQUIRED_TOOLS` (~:108-111).
- ensure_swap / remove_swap on macOS: macOS creates and sizes swap itself (dynamic_pager); there is no fixed swap file to add.  swap_file.py:286-291.
- ensure_swap / remove_swap on Windows: Windows manages its page file automatically by default.  Same lines.  (A customer may still ask for "set a minimum page file"; acceptable as NA today.)
- Legacy child-host command types on every platform (check_virtualization_support, list_child_hosts, create_child_host, enable_wsl, initialize_lxd, initialize_vmm, initialize_kvm, initialize_bhyve, disable_bhyve, enable_kvm_modules, disable_kvm_modules, start/stop/restart/delete_child_host, update_child_agent, setup_kvm_networking, list_kvm_networks): src/sysmanage_agent/operations/child_host_ops_stub.py:58-66, 82-117 and the methods below them return empty lists or `feature_not_licensed` everywhere; current servers drive child hosts with apply_deployment_plan (Pro+).  NA as commands -- but they are still advertised (C-1).
- WSL keepalive on non-Windows: WSL is a Windows feature.  src/sysmanage_agent/wsl/keepalive.py (is_windows gate), child_host_reporter.py:394-.


### C. Collectors

- **FIPS posture on FreeBSD, OpenBSD, NetBSD, macOS**: these OSes have no
  OS-wide FIPS mode; the agent reports `status: not_applicable`
  (`collection/os_info_collection.py:162-185`). (Note: Alpine and Arch are
  reported "disabled" by `_detect_fips_linux`, `:187-198`, though neither
  distribution has a FIPS mode either; arguably should be not_applicable.)
- **Commercial antivirus on FreeBSD, OpenBSD, NetBSD**: Defender for
  Endpoint, CrowdStrike, SentinelOne, Sophos ship no BSD sensors; the
  collector only runs Windows / Darwin+Linux probes
  (`collection/commercial_antivirus_collection.py:98-101`). Accept as NA if
  `vendors.detect` (`commercial_av_vendors.py`) likewise has no BSD vendor.
- **rkhunter on OpenBSD**: not in OpenBSD ports; the BSD branch only checks
  it on FreeBSD/NetBSD (`collection/antivirus_collection.py:141-147`).
- **osquery provider on OpenBSD and NetBSD**: osquery has no port for them;
  the native provider is the floor there (`collection/fact_native.py:17-18`,
  `fact_providers.py` header).
- **WSL info**: a Windows feature (`src/sysmanage_agent/wsl/capability.py`).
- **Package manager health on macOS and Windows**: Homebrew / winget have no
  half-installed state a repair can finish; `package_manager_health.py:215-222`
  returns `wrong_platform`. Acceptable.
- **Hardware health vendor RAID/BMC on macOS**: Macs have no MegaRAID /
  Smart Array / BMC; `hardware_health.py:526` runs vendor CLIs on
  Linux/FreeBSD/Windows only. (OpenBSD/NetBSD have ipmitool in ports, so the
  BMC leg is a minor gap there, not NA.)
- **Linux kernel-hygiene signals (kernel_state.newer_kernel) outside Linux**:
  the kernel is part of the OS update there (`kernel_state.py:66-71`); each
  OS has its own reboot signal in `reboot_state.py`.


### D. Backups

- **Storage / self role, storage actions, storage re-audit on OpenBSD, NetBSD, macOS,
  Windows** -- job_runner.py:63-64 (PLATFORM_ROLES host-only) and the refusal text at
  operations/backup_operations.py:229-233. Reason: a storage host keeps every
  repository on ZFS or btrfs with per-repository snapshots and append-only flags, and
  serves restate-proxy; OpenBSD and NetBSD have neither filesystem, macOS has neither
  (APFS only), and restate has no Windows storage side. Customer-acceptable as "store
  backups on a Linux or FreeBSD machine".
- **cloud_backup_* / cloud_drive_run / cloud_dav_run / cloud_notes_run on OpenBSD, NetBSD,
  macOS, Windows** -- they write under a storage path the host serves for a storage or self
  policy (cloud_backup/layout.py:104-115), so they follow the storage-role NA above.
  cloud_backup/tool.py:58 and kind_tools.py:108 refuse macOS and Windows explicitly; OpenBSD
  and NetBSD are NOT refused there (section 4, item 3).
- **offsite_cloud_run on OpenBSD, NetBSD, macOS, Windows** -- offsite_cloud/operations.py:
  97-101 (`wrong_platform` outside Linux and FreeBSD). Reason: it copies a storage host's ZFS
  datasets; same storage-role NA.
- **equip_backup with proxy on OpenBSD, NetBSD, macOS, Windows** -- restate-proxy runs on
  storage hosts only (equip.py docstring lines 39-45); storage-role NA.
- **cloud_notes_export everywhere but macOS** -- cloud_backup/kind_tools.py:191-200,
  enforced in cloud_backup/kind_operations.py:253-255. Reason: iCloud has no Notes API; the
  only source is a Mac's own NoteStore.sqlite (cloud_backup/notes.py:5-21).
- **drill_probe in the Flatpak** -- a drill runs on a sandbox VM restored from a snapshot;
  a Flatpak agent is never what a restored copy enrolls as. NA.
- **Update scan restate-release entries in the Flatpak** -- no restate visible; nothing to
  list.
- **Storage re-audit in the Flatpak** -- cannot be a storage host.
- **Stay awake in the Flatpak** -- no runs happen there.


## (5) Capability-reporting holes (offered by the server, sure to fail)


Mechanism today: `core/capabilities.py` derives `commands` from the live handler map;
`core/capability_probes.py` removes a command only via `_REQUIRED_TOOLS`,
`_REQUIRED_PLATFORMS`, `_REQUIRED_DISTROS`, `_REQUIRED_LOCATORS` and `_REASONED_LOCATORS`.
Those cover virtualization initializers, Ubuntu Pro, apply_config_profile,
run_malware_scan, backups, cloud backup, off-site copy, repair_package_manager and
package_cleanup.  Nothing else is ever suppressed, so every GAP in rows outside that set is
advertised.  Cross-cutting holes:

- No sandbox awareness: no check of SNAP / SNAP_CONFINEMENT / FLATPAK_ID anywhere in the
  probes (those variables appear only in `operations/system_control.py:433-446`), so the
  strict snap and the Flatpak advertise every mutating command.
- No privilege awareness: nothing suppresses commands whose sudoers rule is missing on a
  non-root build (hostname, user/group, kill_process, quarantine/restore, resync_clock,
  BSD service control, RHEL fips, FreeBSD os_release_upgrade); `is_running_privileged`
  reports those builds as privileged.
- The 19 legacy child-host command types are stubs that always return
  `feature_not_licensed` (`operations/child_host_ops_stub.py`) but stay in `commands`.
- Collectors that cannot read report "nothing there" (no firewall, no Graylog, no time
  service, no roles, no hardware events) rather than "could not read"; the server cannot
  tell a clean host from a blind agent.
- Inapplicable-vs-missing mislabels: equip_backup on unpackaged Linux and off-site copy on
  btrfs are labeled inapplicable (real gaps); OpenBSD/NetBSD without restate read "no NFSv4
  client" (inapplicable) instead of "missing tool".

Suggested shape (from reader E): a `_REQUIRED_PRIVILEGE` table plus a sandbox check in
`capability_probes.py`, emitting REASON_SANDBOXED / REASON_NOT_PRIVILEGED (file reads only,
design rule 3), and per-manager sub-capabilities (uninstall, release-upgrade methods,
repository operations) where a command works for some managers only.  Size M.

Per-area detail:


### A. Packages and updates

The capability report is built from the handler map (`core/agent_utils.py:347-466`) minus `core/capability_probes.py` suppressions.  None of the following is suppressed where it is sure to fail:

1. `update_system` -- advertised on every platform, fails on every platform (GAP-A2).
2. `uninstall_packages` -- advertised everywhere; works only where apt is the manager (GAP-A1).  Not even expressible today: the server needs "uninstall supported for manager X".
3. `install_package` / `install_packages` -- advertised on Alpine (GAP-A3), NetBSD (GAP-A4), strict snap (GAP-A28), Flatpak (GAP-A29).
4. `os_release_upgrade` -- advertised everywhere; the agent implements 4 methods (GAP-A9, A10) and does not report which.  Suggest a `release_upgrade_methods` list in the report (from the dict at `operations/system_control.py:336-371`).
5. `apply_updates` -- the command works, but per-manager appliers are missing (scoop GAP-A21, `windows-upgrade` GAP-A20, `*-release` names GAP-A7, `freebsd-upgrade` GAP-A8, macOS OS updates on arm64 GAP-A22).  The server offers "apply" on rows that must fail.  Suggest reporting `appliable_managers`.
6. Group `repositories` -- advertised on AL2023, Oracle Linux, SLES, Alpine, Arch, OpenBSD where list is empty and add/delete/enable/disable refuse (GAP-A11, NA OpenBSD); delete/enable/disable advertised on macOS, FreeBSD, NetBSD, Windows where they always refuse (GAP-A12); add advertised on FreeBSD/NetBSD where it fails (GAP-A14, A15).
7. `repair_package_manager` -- `unavailable_reason` returns None for all Linux (`collection/package_manager_health.py:215-222`), so it is advertised on RHEL/Fedora/AL2023/SUSE/Alpine/Arch where it returns `not_repairable` (GAP-A17).
8. `enable_package_manager` -- advertised on the BSDs (nothing it can enable: should be suppressed `wrong_platform`), Alpine/Arch (GAP-A16), macOS (Homebrew always manual).
9. `install_gpg_key` / `remove_gpg_key` -- no `_REQUIRED_TOOLS` entry for `gpg`/`gpg2`, so they are advertised on Windows without Gpg4win, macOS without GnuPG and minimal Alpine/BSD installs, where they return "gpg binary not found".  The target-user variant fails on every unprivileged agent (GAP-A18) -- a host property (`runs_unprivileged`) the server could use.
10. `check_updates`, `apply_updates`, `collect_available_packages`, `update_agent` -- advertised on the strict snap and Flatpak (GAP-A28, A29).
11. `package_cleanup` on Flatpak is suppressed, but with reason `wrong_platform` instead of a sandbox reason (GAP-A29).
12. `update_agent` -- advertised on deb/rpm hosts installed from a file where it reports a false success (GAP-A30).


### B. System control

`detect_suppressed` (src/sysmanage_agent/core/capability_probes.py ~:326-371) only knows `_REQUIRED_TOOLS`, `_REQUIRED_PLATFORMS`, `_REQUIRED_DISTROS`, `_REQUIRED_LOCATORS`, `_REASONED_LOCATORS`.  None of the following is covered:

C-1. All 19 legacy child-host commands are advertised on every host that is not excluded by platform (src/sysmanage_agent/core/capabilities.py:218-239 groups "virtualization" and "child_hosts"), but they are stubs (child_host_ops_stub.py) -- `create_child_host`, `start_child_host`, etc. always return `feature_not_licensed`; `check_virtualization_support` returns an empty type list.  Either drop them from the handler map or suppress them with a `legacy_stub` reason.

C-2. User/group commands (group "users_groups") advertised on the 8 unprivileged builds and on Alpine without shadow (G-1, G-2).

C-3. `change_hostname` advertised on all unprivileged Linux, FreeBSD, NetBSD, OpenBSD, Alpine (G-4..G-7).

C-4. `kill_process` advertised on the 8 unprivileged builds (G-8).

C-5. `resync_clock` advertised on the 8 unprivileged builds, where the handler itself already knows it will answer `not_privileged` (clock_resync.py:165).  A probe could reuse `_privileged()`.

C-6. `get_service_status` advertised on Alpine, the BSDs, macOS, Windows (G-12); `restart_service` advertised on every non-systemd host (G-13); `service_control` advertised on FreeBSD/NetBSD where it fails without sudo (G-10).

C-7. `fips_enable`/`fips_disable` advertised everywhere, including the BSDs, macOS, Alpine, Arch, Debian, openSUSE where FIPS does not exist, and EL9/AL2023 where sudoers blocks it.  Needs a `_REQUIRED_PLATFORMS`/distro entry (Ubuntu, RHEL-like, AL2023, SLES, Windows) plus a tool check (`pro` / `fips-mode-setup`).

C-8. `ensure_swap`/`remove_swap` advertised on macOS and Windows, where swap_file.py refuses with `unsupported_os` (NA, but should be reported not_applicable), and on btrfs/ZFS hosts where it refuses.

C-9. `apply_config_profile` is advertised wherever ansible-playbook is on PATH, including the unprivileged builds where profiles cannot change system state (G-16).

C-10. `execute_script` advertised on BSDs where the default shell path is wrong (G-17); `sync_custom_metrics` advertised on Windows where python3/sh are absent (G-22).

C-11. Sandboxed builds: neither probe module knows about Flatpak (`FLATPAK_ID`) or the strict snap (`SNAP_NAME` + confinement).  Everything in G-28/G-29 is advertised there.  A `sandboxed` reason code applied to every mutating group would close it.

C-12. Privilege flag: `is_running_privileged()` (core/agent_privileges.py:76-110, 249-255) returns True for an unprivileged agent whose sudoers grants service control and a package manager -- which is every packaged build -- so the server's "privileged" gating does not catch any of G-1, G-4, G-5, G-8, G-9, G-10.


### C. Collectors

The capability report (`core/capability_probes.py`) gates none of these
commands except `run_malware_scan` (`_REQUIRED_LOCATORS`, `:172-176`). So:

- **kill_process** is advertised on every unprivileged agent (8 platforms)
  and on the strict snap and Flatpak, where it always fails with Access
  denied for other users' processes. Needs a probe (root, or a sudoers kill
  rule present).
- **quarantine_file / restore_file** advertised everywhere; fail with
  `permission_denied` on unprivileged agents, the strict snap and Flatpak.
  The UI offers "Quarantine" on findings it cannot move.
- **sync_custom_metrics** advertised on Windows where no allowed interpreter
  runs; failures surface per sample (`error_detail`) rather than as
  "unsupported".
- **collect_diagnostics** advertised on BSD/macOS/Alpine; returns success
  with mostly empty sections, so the operator cannot tell "nothing wrong"
  from "not collected".
- **collect_roles / role_data** on Alpine, OpenBSD, NetBSD-without-pkgin:
  an empty role list is indistinguishable from "no roles".
- **firewall_status_update**: an unreadable firewall is sent as
  `_empty_status()` = `firewall_name None, enabled False`
  (`firewall_collector.py:83-92`); the server cannot tell "no firewall" from
  "could not read it". On Debian/AL2023/Arch/FreeBSD/NetBSD and macOS with
  the Application Firewall this can drive a false "firewall off" finding.
  Needs a `status: unreadable/not_privileged` field.
- **graylog_status_update** on macOS and Alpine: "not attached" sent where
  the agent simply cannot tell.
- **time_status_update** on Alpine (busybox ntpd/OpenNTPD): "no time
  service" sent where one runs.
- **Hardware events**: the server is never told the event listener is off
  (`hardware_event_loop.py:79-86` only logs). Hosts silently get the periodic
  report only.
- **repair_package_manager** (part A's, noted here):
  `package_manager_health.unavailable_reason` returns None for every Linux
  (`package_manager_health.py:215-222`), so the command is advertised on
  SUSE, Alpine, Arch (no manager checked) and on RHEL/Fedora/AL2023 where
  dnf is checked but `repairable` is False (`:92`).
- **Strict snap / Flatpak**: nothing in `capability_probes.py` knows the
  agent is sandboxed; every command is advertised as on a normal Linux host.

Done right already (server is told, not just given empty data):
hardware identity per-field status (`hardware_identity.py:53-62`, incl.
`needs_sudo_rule`), compliance evidence `sources` (`compliance_evidence.py:15-22`),
hardware health `sources` (`hardware_health.py:115-119`), network discovery
`methods` (`network_discovery_collection.py:58-61, 521-541`), fact coverage
(`fact_native.py:912-918`, `insufficient_privilege`), malware scan legs.


### D. Backups

1. **No sandbox awareness** -- core/capability_probes.py has no notion of Flatpak
   (`FLATPAK_ID`) or strict snap (`SNAP_NAME` + confinement). Consequences:
   backup_configure / backup_run / backup_restore report `missing_tool` (operator told to
   install restate, restate_probe.py:143-144) or `tool_outdated`; equip_backup in the
   strict snap reads the HOST's /etc/os-release (snapd maps host /etc) and is ADVERTISED
   on Ubuntu, then fails on `sudo -n add-apt-repository`; cloud_backup_enable /
   cloud_dav_run / cloud_notes_run are advertised on Linux (tool.py:58, kind_tools.py:108)
   and fail; check_backup_storage is correctly advertised (it works). In the Flatpak,
   equip_backup reads the runtime's os-release (ID=org.freedesktop.platform) and is
   accidentally right (`wrong_platform`). Fix: one `sandboxed` reason in
   INAPPLICABLE_REASONS applied to every privileged command.
2. **OpenBSD / NetBSD without restate, or with an old restate, read "not applicable"** --
   backup/restate_probe.py:140-142 tests NO_NFSV4 BEFORE `missing_tool`
   (restate_probe.py:143) and before `tool_outdated`: a NetBSD or OpenBSD host with no
   restate, or with one that cannot capture through restate-proxy (production netbsd and
   t480 ran 3.5.0.3), reports `no_nfsv4_client`, which capability_probes.py:85-87 counts as
   INAPPLICABLE. The operator is told the host can never back up when "Equip" or "Repair or
   upgrade restate" would fix it. Same for Windows with an old restate (Windows without
   restate is caught first at line 137). Fix: on NO_NFSV4 systems return `missing_tool`
   when no executable and `tool_outdated` when features lack `captures_remote`; keep
   `no_nfsv4_client` only for an NFS-only target, which is per-policy, not per-host.
3. **Cloud backup advertised on OpenBSD and NetBSD** -- cloud_backup/tool.py:58
   (`SUPPORTED_SYSTEMS`) and kind_tools.py:108 (`STORAGE_SYSTEMS`) include OpenBSD and
   NetBSD, and kind_tools.py:51-60 pins rclone for them, so cloud_backup_enable/remove/run,
   cloud_drive_run, cloud_dav_run and cloud_notes_run are advertised (or `missing_tool`,
   implying Enable will make them work); every one is refused at layout.py:110-115 because
   those systems can never hold a storage policy (job_runner.py:63). Fix: take OpenBSD and
   NetBSD out of both tuples (or derive them from job_runner.roles_for).
4. **equip_backup reports genuine gaps as `wrong_platform` (inapplicable)** --
   equip.py:181-185 maps "no target" to `wrong_platform` for AL2023, Arch, SLES/Leap 15,
   Ubuntu interim, BSD arm64 and macOS-without-Homebrew (GAPs 4-8, 10). That hides them from
   the "limited agent" count; they should be a distinct `not_packaged` code (not in
   INAPPLICABLE_REASONS) so the server can say "restate is not packaged for this OS yet".
5. **equip_backup's proxy variant claims success without restate-proxy** (GAP 11) -- not a
   capability bit at all: the server cannot tell an EL/openSUSE/Alpine storage host it
   cannot serve a proxy target until the configure fails.
6. **Encrypted restore advertised where it cannot work** -- backup_restore is advertised on
   macOS and Windows (restate_probe returns None there) but every `needs_key` read fails
   (GAPs 1-2); NetBSD packaged agents likewise (GAP 3). No capability or ability says
   "cannot read an encrypted repository here".
7. **offsite_cloud_run reports `no_zfs` (inapplicable) on btrfs storage hosts** --
   capability_probes.py:84-87 puts REASON_NO_ZFS in INAPPLICABLE_REASONS; for a btrfs
   storage host this is a real gap (GAP 9), not "does not apply".
8. **Proxy target on Alpine** -- nothing reports that an OpenRC storage host cannot run
   restate-proxy as a service (GAP 12); the server would offer a proxy target.
9. **backup_run is suppressed when restate is missing although drill_probe needs no
   restate** (operations/backup_operations.py:660-664 skips the probe for drill_probe, but
   capability_probes.py:183-186 suppresses the whole command). Low impact: a restored copy
   carries restate.
10. cloud_backup_run's reason (`_cloud_run_reason`, capability_probes.py:230-245) and the
    kind reasons depend on files in the state dir; consistent with the handlers. No hole
    found. check_backup_storage (storage_reach.py:70-75, never unavailable) matches the
    handler on every OS. cloud_notes_export (Darwin only) matches.


### E. Installers

core/capability_probes.py has no sandbox awareness: nothing checks SNAP_NAME /
SNAP_CONFINEMENT / FLATPAK_ID (grep: those variables appear only in
operations/system_control.py:433,446). So the strict snap and the Flatpak advertise
install_packages, reboot_system, change_hostname, service_control, create_host_user,
update_agent (strict snap) and the rest as available. Likewise nothing suppresses
commands whose sudoers rule is missing on the running OS (hostname, user/group,
resync_clock on non-root deployments; fips on RHEL; os_release_upgrade on FreeBSD).
Fix: a `_REQUIRED_PRIVILEGE` table in capability_probes.py - a command needs root or
a named sudo rule; `detect_suppressed` drops it with REASON_SANDBOXED (snap strict,
Flatpak) or REASON_NOT_PRIVILEGED (non-root and rule absent; probe by reading the
packaged sudoers file path, design rule 3 allows file reads). Size M.


## (6) Installer and packaging gaps per platform

### Privilege model per install method

| Platform / method | Service | Runs as | Python | Privilege path | Sudoers installed? |
|---|---|---|---|---|---|
| Ubuntu/Debian .deb | systemd installer/ubuntu/sysmanage-agent.service:9-18 | sysmanage-agent (+CAP_NET_RAW) | /opt/sysmanage-agent/.venv | sudo -n allowlist | yes, installer/ubuntu/debian/rules:89-91 |
| RHEL/EL9/EL10/Fedora/AL2023 .rpm | systemd installer/centos/sysmanage-agent.service:9-18 | sysmanage-agent (+CAP_NET_RAW) | /opt venv; python3.12 on EL9/AL2023 (spec:41-50) | sudo -n | yes, installer/centos/sysmanage-agent.spec:165-168 |
| openSUSE/SLES .rpm | systemd installer/opensuse/sysmanage-agent.service:9-18 | sysmanage-agent | /opt venv | sudo -n | yes, opensuse spec:188-191 |
| Arch (AUR) | systemd installer/arch/sysmanage-agent.service:9-18 | sysmanage-agent (sysusers) | system /usr/bin/python3 | sudo -n | yes, packaging/aur/PKGBUILD:93-95 |
| Alpine .apk | OpenRC installer/alpine/sysmanage-agent.initd:7-14 (no command_user) | root | pinned or system python3 | none needed (root) | NO (installer/alpine/sysmanage-agent.sudoers is never installed by APKBUILD) |
| FreeBSD release .pkg / port | rc.d installer/freebsd/sysmanage-agent.rc, packaging/freebsd-ports/.../files/sysmanage-agent.in:36 | sysmanage-agent | bundled or port python | sudo -n | yes (post-install.sh:26; port Makefile:113-116) |
| OpenBSD release package | rc.d installer/openbsd/files/sysmanage_agent.rc:5-6 (daemon_user commented out) | root | /usr/local/bin/python3 | none needed (root) | doas file exists but is not installed (PLIST has no entry) |
| OpenBSD ports-tree copy | packaging/openbsd-ports/.../pkg/sysmanage-agent.rc:6 | _sysmanage | port python | doas -n | NO doas file, NO @newuser (see GAP E-6) |
| NetBSD .tgz | rc.d installer/netbsd/sysmanage_agent.rc:24,62 (su -m) | sysmanage-agent | bundled python3.12 | sudo -n | yes if sudo is present (+INSTALL:84-96), else a warning only |
| macOS .pkg | LaunchDaemon (Makefile:1312-1348), no UserName key | root | pinned python, venv built in postinstall | none needed (root) | n/a |
| macOS Homebrew | brew services (packaging/homebrew/sysmanage-agent.rb:94-109) | the invoking user | brew python@3.12 | none | n/a - unprivileged (see GAP E-16) |
| Windows x64 / ARM64 MSI | NSSM service (installer/windows/create-service.ps1:186-220) | LocalSystem (NSSM default, no ObjectName set) | bundled python | none needed | n/a |
| snap strict (published) | snapd daemon installer/ubuntu-snap-strict/snapcraft.yaml | root inside strict confinement | pinned python | none - interfaces only | n/a |
| snap classic (NOT published) | installer/ubuntu-snap/snapcraft.yaml:25-52 | root, classic | broken (see GAP E-11) | host sudo not used | n/a |
| Flatpak | systemd USER unit (installer/flatpak/sysmanage-service-install.sh) | the desktop user, sandboxed | /app python 3.12.16 | none | n/a |

Non-root deployments where the sudoers allowlist is the ONLY path to root:
Debian/Ubuntu, RHEL family, Fedora, AL2023, openSUSE/SLES, Arch, FreeBSD, NetBSD.
Root deployments (sudoers irrelevant): Alpine, OpenBSD (release), macOS .pkg, Windows.

### Gaps

| # | Platform | Gap | Evidence (file:line) | Fix idea | Size |
|---|---|---|---|---|---|
| E-1 | Arch | ROADMAP 28.16 issue (openSUSE unit, /opt venv path, missing user, no sudoers) is FIXED in the tree: PKGBUILD now installs installer/arch/ unit, sysusers, tmpfiles and sudoers. Remaining: `depends=('python>=3.9')` while the agent floor is 3.11; `sha256sums=('SKIP')` so the AUR build (also used by self-upgrade, agent_self_upgrade.py:369-375) verifies nothing; `arch=('any')` but nothing proves arm (Arch ARM) | packaging/aur/PKGBUILD:5-10 (fix note), 36, 59, 32, 83-95 | bump to python>=3.11; publish a real sha256 (release job seds it like pkgver); tick the ROADMAP sub-item after an install-and-upgrade proof | S |
| E-2 | Alpine | installer/alpine/sysmanage-agent.sudoers (187 lines) is dead: APKBUILD never installs it and the service runs as root. And `sudo` is not a dependency, yet many code paths prefix `sudo` unconditionally (hostname_operations.py:111,131,149; system_control.py:126,128,242; linux_repository_operations.py:338,357,502-697; update_detection_linux.py:430-567; package_operations.py:516-577,767-777; package_cleanup.py:290). On an Alpine host without sudo those fail with "sudo: not found" even though the agent is root | installer/alpine/APKBUILD:30-46 (depends), 60-140 (package(), no sudoers); installer/alpine/sysmanage-agent.initd:7-14 | either add `sudo` to depends, or (better) route every site through one helper that drops sudo when euid==0 (like core/agent_privileges.py:339 / linux_update_applicators._sudo_prefix); delete the dead sudoers or document it | S (dep) / M (helper) |
| E-3 | Alpine | initd exports SYSMANAGE_DB_DIR, which nothing reads (only SYSMANAGE_DB_PATH, src/database/init.py:107); a custom DB dir in conf.d is silently ignored (default works only because the fallback is the same path) | installer/alpine/sysmanage-agent.initd:19,29; installer/alpine/sysmanage-agent.confd:7 | export SYSMANAGE_DB_PATH=$dir/agent.db | S |
| E-4 | OpenBSD (release) | Agent runs as root "for testing (user _sysmanage not registered)"; the doas file is shipped in the source tree but not installed, and OpenBSD doas never reads /etc/doas.d anyway | installer/openbsd/files/sysmanage_agent.rc:6,25; installer/openbsd/files/sysmanage_agent.doas:5-9; installer/openbsd/pkg/PLIST:6-7 (@newuser commented out) | decide: keep root and delete the doas file, or register the uid, install a doas.conf snippet with a pkg-readme step, and fix every unconditional `sudo` site for OpenBSD | M |
| E-5 | OpenBSD (release) | `sysmanage-malware-scan` helper not packaged (only sysmanage-drill-firewall is in PLIST); harmless while root, a gap if E-4 moves to _sysmanage | installer/openbsd/pkg/PLIST:16 | add sbin/sysmanage-malware-scan to PLIST | S |
| E-6 | OpenBSD (ports-tree copy for upstream) | rc sets daemon_user=_sysmanage, but PLIST has no @newuser/@newgroup, no rc_pre creating /var/db/sysmanage-agent owned by it, and no doas rules: as submitted the daemon cannot start/write its DB, and could not elevate if it did. Diverges from the release copy (root) | packaging/openbsd-ports/sysutils/sysmanage-agent/pkg/sysmanage-agent.rc:6; pkg/PLIST:2 (only @rcscript) | make one source of truth: generate the ports copy from installer/openbsd, add @newuser and doas readme, or run as root in both | M |
| E-7 | FreeBSD | No devfs rule gives the sysmanage-agent user /dev/bpf, so passive ARP/ND network discovery (collection/network_bpf.py:7-11 "Root is required") cannot run on the non-root FreeBSD deployment; Linux gets CAP_NET_RAW from the unit, the BSD rc scripts give nothing | installer/freebsd/sysmanage-agent.rc (no devfs/bpf); packaging/freebsd-ports/.../files/sysmanage-agent.in | ship a devfs.rules ruleset (add path 'bpf*' mode 0660 group sysmanage-agent) applied in rc start_precmd, or a root helper via sudo | M |
| E-8 | NetBSD | Same as E-7: /dev/bpf is root-only, agent runs as sysmanage-agent via `su -m` | installer/netbsd/sysmanage_agent.rc:62 | chgrp/chmod /dev/bpf in +INSTALL or rc start_precmd, or a sudo helper | M |
| E-9 | NetBSD | +BUILD_INFO hard-codes OS_VERSION=10.1 and MACHINE_ARCH=x86_64 (pkg_add warns on other releases and refuses a different MACHINE_ARCH); this is the ROADMAP "BUILD_INFO" item, still open. Package home dir is the code dir and is chowned to the agent user, so the agent can rewrite its own code and the helper scripts under it | installer/netbsd/+BUILD_INFO:1-4; installer/netbsd/+INSTALL:20-33 | generate +BUILD_INFO from the build host (uname -r/-p); keep code root-owned, give the account /var/db/sysmanage-agent as home | S |
| E-10 | NetBSD | sudoers is installed only if sudo is already present; otherwise a warning and an agent with no privilege path (sudo not a declared dependency of the .tgz) | installer/netbsd/+INSTALL:86-96 | add sudo as a DEPENDS in +CONTENTS (@pkgdep sudo-[0-9]*) | S |
| E-11 | snap classic (installer/ubuntu-snap) | Not published by build-and-release.yml (only deploy-snap-strict at .github/workflows/build-and-release.yml:4480), but `make snap` still builds it and it is broken: base core22 (python 3.10) while the wrapper execs `$SNAP/usr/bin/python3.13` with a python3.13 PYTHONPATH; hand-kept python-packages list lacks bcrypt, aiofiles, defusedxml, Mako, idna, packaging (the strict snap fixed exactly this on 2026-12-09); amd64 only | installer/ubuntu-snap/snapcraft.yaml:23-25 (base), 34-35, 73-81, 140-146 | delete it, or port the strict snap's pinned_python.py build into it and publish it as the full-management snap | M |
| E-12 | snap strict | Only `build-on: amd64` - no arm64 snap, although .deb/.rpm/Alpine ship aarch64 | installer/ubuntu-snap-strict/snapcraft.yaml:32 | add build-on/build-for arm64 (pinned python has aarch64 builds) | S |
| E-13 | snap strict | Self-upgrade runs `snap refresh --no-wait sysmanage-agent-strict` through the shell (operations/system_control.py:446-452), but the strict snap declares no snapd-control plug and has no `snap` binary inside its mount namespace: Update agent is sure to fail. snapd auto-refresh covers the real need | installer/ubuntu-snap-strict/snapcraft.yaml:40-46 | in strict confinement answer "snapd refreshes this agent automatically" (like the Flatpak branch) and suppress update_agent in capabilities | S |
| E-14 | Flatpak | Built for x86_64 only (pip download --platform manylinux x86_64) | .github/workflows/build-and-release.yml:1942-1943 | add an aarch64 build | M |
| E-15 | Flatpak | Self-upgrade is handled (agent exits 75, user unit runs `flatpak update` in ExecStartPre) - not a gap - but it only works with the user unit from installer/flatpak/sysmanage-service-install.sh; `flatpak run` by hand never updates | operations/system_control.py:433-444; installer/flatpak/sysmanage-service-install.sh (ExecStartPre) | document; nothing to build | S |
| E-16 | macOS Homebrew | Formula is an unpublished stub (tap does not exist; release job dry-run) AND cannot build: `venv.pip_install_and_link buildpath` needs a setup.py/pyproject.toml, and the repo has neither. The Intel pin `cryptography<49` contradicts requirements-prod.txt `cryptography>=50.0.0`. `brew services` runs as the user, so every privileged feature fails; and the agent's macOS self-upgrade installs the .pkg into /opt, which would fork a Homebrew install | packaging/homebrew/sysmanage-agent.rb:5-36, 79-83, 94-109; requirements-prod.txt:4 | drop Homebrew as a channel (the .pkg is the macOS path) or add pyproject.toml, `require_root true` in the service block, and make self-upgrade use `brew upgrade` when installed by brew | M |
| E-17 | macOS .pkg | postinstall builds the venv with pip from PyPI at install time (Makefile:1386-1404): an offline or air-gapped Mac cannot install or self-upgrade; the generated example config uses keys the agent does not read (token, features.*) | Makefile:1360-1460 | vendor wheels into the .pkg (as the MSI bundle and strict snap do); regenerate the example from sysmanage-agent-system.yaml | M |
| E-18 | Windows ARM64 | NSSM is the 2.24 win64 (x64) binary on both architectures; ARM64 relies on x64 emulation, which Windows 10 on ARM does not have (Windows 11 ARM does) | installer/windows/build-msi.ps1:97-100 | document Windows 11 ARM64 only, or service-host the agent natively (pywin32 service / sc.exe with a small ARM64 shim) | M |
| E-19 | Windows | Service creation feeds NSSM 8.3 short paths; with 8.3 name generation disabled on the volume (fsutil 8dot3name, common on hardened images and non-system volumes) Get-ShortPath silently returns the long path and NSSM gets an unquoted path with spaces | installer/windows/create-service.ps1:156-186 | quote the long paths for NSSM instead of relying on 8.3 names | S |
| E-20 | Windows winget | Stub lists x64 only and an asset name (`sysmanage-agent-<v>-x64.msi`) that the release does not publish (`-windows-x64.msi`, workflow:1006); job is dry-run | packaging/winget/sysmanage.sysmanage-agent.yaml (Installers block) | fix the URL template, add an arm64 installer entry | S |
| E-21 | FreeBSD | Self-upgrade downloads `sysmanage-agent-<v>.pkg` (operations/agent_self_upgrade.py:94-97), which the release publishes only as the LEGACY copy of the FreeBSD 14 build (workflow:1262-1273, 1443-1446); a FreeBSD 15 host is "upgraded" to the 14 package (different Python choice) | operations/agent_self_upgrade.py:94-97 | channel template `-freebsd{major}.pkg`, keep legacy as fallback | S |
| E-22 | FreeBSD (port) | `USES=python:3.10+` below the 3.11 floor | packaging/freebsd-ports/sysutils/sysmanage-agent/Makefile:39 | python:3.11+ | S |
| E-23 | RHEL/AL2023/EL10/openSUSE/SLES/Debian | Self-upgrade is `dnf upgrade` / `zypper update` / `apt-get install --only-upgrade` of the installed package (system_control.py:457-470): works only when a repo carrying the agent is configured (COPR/OBS/PPA). A host installed from a downloaded .rpm/.deb (or Debian, which the Ubuntu PPA does not serve) reports success and upgrades nothing - the FreeBSD 2026-12-10 problem, unfixed on Linux. COPR chroot list (EL10, AL2023) and OBS SLES targets live outside the repo | operations/system_control.py:457-472; .github/workflows/build-and-release.yml:4430-4466 | detect "no repo provides sysmanage-agent" and fall back to the agent-repository download path used for Alpine/BSDs | M |
| E-24 | All BSD/Alpine/macOS/Windows | Release packages built for amd64/x86_64 only on FreeBSD, NetBSD, OpenBSD (and restate equip on FreeBSD admits only `-amd64.pkg`) | installer/freebsd/sysmanage-agent.sudoers:155-156; installer/netbsd/+BUILD_INFO:3 | add aarch64 builds where the OS supports it, or state amd64-only in the platform page | M |

### Sudoers cross-check

Method: every `sudo`/`doas` call site in src/ (285 lines) mapped to its binary,
then each binary looked up in each sudoers file (basename match over non-comment
lines; argument constraints spot-checked). Only non-root deployments matter:
Deb/Ubuntu (U), RHEL-family + Fedora + AL2023 (R, installer/centos), openSUSE/SLES (S),
Arch (A), FreeBSD (F), NetBSD (N). Y = rule present, - = missing, n/a = not that OS.

| Needed by (code) | Binary / form | U | R | S | A | F | N | Effect when missing |
|---|---|---|---|---|---|---|---|---|
| change_hostname, Linux: operations/hostname_operations.py:111,131,149 | hostnamectl set-hostname; tee /etc/hostname; hostname | - | - | - | - | n/a | n/a | change_hostname fails on every packaged Linux agent |
| change_hostname, FreeBSD: hostname_operations.py:258,270 | hostname; sysrc hostname= | n/a | n/a | n/a | n/a | hostname -, sysrc Y | n/a | runtime rename refused, so the whole command fails |
| change_hostname, OpenBSD/NetBSD: hostname_operations.py:311,323 | hostname; tee /etc/myname | n/a | n/a | n/a | n/a | n/a | - | fails on NetBSD; on OpenBSD it calls `sudo`, which OpenBSD does not have (fails even as root) |
| create/delete_host_user/group: operations/user_account_operations.py:219-769 | useradd/groupadd/userdel/groupdel (Linux), pw (FreeBSD), useradd (NetBSD) - run WITHOUT sudo (no prefix at all, _run_command:774-790) | - | - | - | - | - | - | always fails on every non-root deployment; works only on root ones (Alpine, OpenBSD, macOS, Windows) |
| resync_clock: operations/clock_resync.py:55-59,165-167 | refuses up front unless euid==0; no sudo path; no chronyc/timedatectl/ntpdate/sntp rules exist anywhere | - | - | - | - | - | - | returns not_privileged on every non-root deployment |
| fips_enable/disable: operations/system_control.py:126-128 | `sudo pro enable/disable fips` (U ok via pro enable *), `sudo fips-mode-setup` (R) | Y | - | n/a | n/a | n/a | n/a | FIPS toggle fails on RHEL-family |
| os_release_upgrade FreeBSD: system_control.py:368-369 | `sudo PAGER=cat freebsd-update ...` (needs SETENV and a freebsd-update rule) | n/a | n/a | n/a | n/a | - | n/a | FreeBSD release upgrade always refused |
| FreeBSD system update apply: collection/update_detection_bsd.py:249,265 | freebsd-update run with NO sudo (also `-r RELEASE` literal) | n/a | n/a | n/a | n/a | - | n/a | base-system update apply fails as non-root |
| child host listing: communication/child_host_reporter.py:69-81 | `sudo vm list` (vm-bhyve), `sudo virsh list`, `sudo vmctl status` | virsh Y | Y | Y | Y | vm - | n/a | FreeBSD bhyve guests never listed (error swallowed by `|| true`); OpenBSD vmctl via `sudo` which does not exist |
| hardware health: collection/hardware_health_privilege.py:26 | smartctl, ipmitool (btrfs, lvs Linux only) | Y | Y | Y | Y | - | - | SMART and BMC on FreeBSD/NetBSD come back unknown |
| firewall status: operations/firewall_collector.py:39,170,193 | `ufw status verbose` via sudo; `iptables -L -n` and `nft list ruleset` run WITHOUT sudo | ufw Y; iptables/nft - | ufw -, ipt/nft - | ufw -, ipt/nft - | ufw -, ipt/nft - | n/a | n/a | hosts filtering with raw iptables/nftables (Debian without ufw, Arch, RHEL without firewalld) report no firewall; ufw on Arch/openSUSE reported off |
| network discovery passive ARP | AF_PACKET / BPF | CAP_NET_RAW via unit | Y | Y | Y | - (no bpf access, E-7) | - (E-8) | BSD discovery limited to active sweep |
| malware AV DB refresh rules | freshclam | - | Y | Y | Y | Y | Y | Ubuntu is the only allowlist without freshclam; no OSS call site found (src has no `freshclam` argv) so it matters only for Pro+ antivirus plans - unverified |
| commercial AV status: collection/commercial_av_vendors.py:178 | sentinelctl, mfetpcli, sophosctl | Y | Y | Y | - | n/a | n/a | Arch lacks them (vendors do not support Arch: arguably n/a) |
| CA trust refresh (deploy plans) | update-ca-certificates (Debian, SUSE) vs update-ca-trust (RHEL, Arch) | Y both | trust Y | update-ca-certificates - (SUSE has no update-ca-trust; its tool is update-ca-certificates) | trust Y | certctl Y | - | certificate deployment on openSUSE/SLES and NetBSD cannot refresh the trust store - verify which name Pro+ plans send |
| self-upgrade (agent_self_upgrade.py:203-235, 369-375; system_control.py:457-470) | apt-get / dnf / zypper / pacman -U + systemctl restart / pkg install + service / pkg_add -u + /etc/rc.d/* restart | Y | Y | Y | Y | Y | Y | covered everywhere it is non-root |
| swap floor (operations/swap_file.py:175-358) | dd/chmod/mkswap/swapon/swapoff (Linux), dd/swapon -aL/swapoff md99/mdconfig (FreeBSD), dd/swapctl (NetBSD) | Y | Y | Y | Y | Y | Y | covered |
| package installs / repos (package_operations, linux_repository_operations, update_detection_linux) | apt, apt-get, add-apt-repository / dnf, yum / zypper / pacman / snap / flatpak / pkg / pkgin | Y | Y | Y | Y | Y | Y | covered |
| Pro+ deployment plans with `sudo: true` (operations/generic_deployment_plan.py:410-411) | whatever the server's engines send | ? | ? | ? | ? | ? | ? | UNVERIFIED from this repo: needs the Pro+ engines' command inventory diffed against these files |

Rules present on one allowlist but missing on its siblings (beyond the table):
- Ubuntu lacks `reboot` (has shutdown -r only) while R/S/A/F/N have it - fine as long as the code uses shutdown (system_control.py:36-47 does).
- FreeBSD/NetBSD lack auditctl, cat (DMI) and getenforce: Linux-only facilities, n/a.
- FreeBSD lacks `tee` except one backup-key regex (sudoers:178) and `pkill`/`hostname`; NetBSD lacks `tee`, `pkill`, `zfs`, `smartctl`, `ipmitool`, `sysrc` (n/a) and `mount_tmpfs`/`mdconfig` (n/a).
- Alpine's sudoers (dead file, E-2) grants iptables/nft/rc-service that no Linux sudoers grants - copy iptables -L / nft list ruleset read forms into U/R/S/A to fix the firewall row above.

Unconditional `sudo` call sites (break on root deployments without sudo - Alpine
and OpenBSD - and on OpenBSD always): hostname_operations.py:111-323;
system_control.py:126,128,242,340-369,464-470,554; ubuntu_pro_operations.py:73-238;
linux_repository_operations.py:338,357,502-697; package_operations.py:516-577,767-777;
repository_operations.py:399-403; update_detection_linux.py:430-567;
update_detection_bsd.py:611,651; antivirus_collection.py:585;
lxd_firewall_helper.py:56-232; child_host_reporter.py:69-81 (`sudo vmctl` on OpenBSD);
package_cleanup.py:290; package_cleanup_caches.py:115; package_manager_operations.py:42,245,289;
bsd_macos_repository_operations.py:233. One shared `elevate(argv)` helper
(root -> bare, OpenBSD -> doas -n, else sudo -n) fixes the whole class (M).

### snap and Flatpak confinement limits

### snap strict (sysmanage-agent-strict, the only published snap)
Plugs: network, network-bind, system-observe, hardware-observe, mount-observe,
log-observe (installer/ubuntu-snap-strict/snapcraft.yaml:40-46). Self-described
"read-only monitoring" (:3-15). Runs as root but the AppArmor/seccomp profile allows
only those interfaces. Cannot do:
- host package install/remove/update/apply_updates, repos, GPG keys, package_cleanup, repair_package_manager (no apt/dnf binaries, no write to /var/lib/dpkg; would need classic)
- service_control / restart_service (no systemctl; no service-control interface)
- reboot/shutdown (no `shutdown` plug)
- kill_process (no process-control plug)
- change_hostname (no hostname-control), resync_clock (no time-control)
- user/group create/delete (no access to /etc/passwd writes)
- firewall status beyond reads (no firewall-control; nft/iptables reads need network-control)
- passive network discovery (AF_PACKET needs network-control) - active sweep only
- hardware health SMART/IPMI (no block-devices / raw-usb / i2c)
- ensure_swap, fips, ubuntu_pro_*, os_release_upgrade, deploy_files / apply_deployment_plan writing outside $SNAP_COMMON, execute_shell/script against the host (runs inside the sandbox), config profiles, backups/restate, malware scan of the host filesystem outside what home/system-observe expose
- update_agent (E-13: no snapd-control, no snap binary)
- reading /etc beyond what system-observe/hardware-observe expose; certificates outside allowed paths - unverified per collector
None of this is reported in capabilities (see section 5 hook below).

### snap classic (not published)
Classic confinement = full host access; limits are only the broken build (E-11).

### Flatpak (org.sysmanage.Agent)
finish-args: --share=network, --filesystem=/sys:ro, --filesystem=/var/log:ro,
system-talk to systemd1 and NetworkManager, --device=all, xdg-config/sysmanage,
xdg-data/sysmanage (installer/flatpak/org.sysmanage.Agent.yaml:9-30). Runs as the
desktop USER from a systemd user unit. Cannot do:
- anything requiring root: packages, repos, users, hostname, swap, fips, clock, firewall changes, reboot/shutdown (systemd1 talk exists, but logind/polkit decide and the agent shells out to `shutdown`, which is not in the runtime)
- host /etc and /proc: Flatpak reserves both (manifest:14-15), so os-release, users, certificates (/etc/ssl), process list (own PID namespace: only sandbox processes), firewall, packages inventory (no host dpkg/rpm db) all come back sandbox-relative or empty
- service_control via `systemctl` (binary absent; D-Bus talk is granted but the code does not use D-Bus)
- network discovery passive (no CAP_NET_RAW)
- backups/restate, malware scan of host paths (only /sys and /var/log visible)
- execute_shell/script/command sequences run inside the sandbox, not on the host
- update_agent: handled by exit + ExecStartPre flatpak update (works, E-15)
- architecture: x86_64 only (E-14)


### Privileged binaries each handler invokes, per OS (inputs to the sudoers check)

#### System control

"no sudo" = invoked without sudo even on unprivileged builds (needs a code fix, not only a rule).

| Handler | Linux (deb/rpm/arch) | Alpine (root) | FreeBSD | OpenBSD (root) | NetBSD | macOS (root) | Windows (SYSTEM) |
|---|---|---|---|---|---|---|---|
| restart_service | `sudo systemctl restart <svc>` (granted) | same, broken (no systemctl, maybe no sudo) | same, broken | same, broken | same, broken | same, broken | same, broken |
| service_control | `sudo -n systemctl start/stop/restart/enable/disable <svc>` (granted) | `rc-service <svc> <a>`, `rc-update add/del <svc> default` | `service <svc> <a>`, `sysrc <svc>_enable=YES/NO` -- no sudo (rules exist, unused) | `rcctl <a> <svc>` | `/etc/rc.d/<svc> <a>` -- no sudo (rules exist for start/stop/restart/status); enable/disable = in-process write of /etc/rc.conf + copy to /etc/rc.d (no rule possible as written) | `launchctl start/stop/kickstart -k/enable/disable` | `sc.exe start/stop/config` |
| get_service_status | `systemctl is-active` (no sudo needed) | -- | -- | -- | -- | -- | -- |
| reboot / shutdown | `sudo shutdown -r/-h +1` (granted) | `shutdown -r/-h +1` (see U-2) | `sudo /sbin/shutdown -r/-h +1` (granted) | `/sbin/shutdown` (doas grant exists) | `sudo /sbin/shutdown -r/-h +1` (granted) | `/sbin/shutdown` | `shutdown /r /s /t 60` |
| fips | `sudo pro enable/disable fips --assume-yes` (granted on Ubuntu); `sudo fips-mode-setup --enable/--disable` (NOT granted in centos/opensuse/arch) | -- | -- | -- | -- | -- | `reg add HKLM\...\FipsAlgorithmPolicy` |
| ubuntu_pro_* | `sudo pro attach --no-auto-enable <token>`, `sudo pro detach --assume-yes`, `sudo -n pro enable/disable <svc> --assume-yes` (granted, ubuntu sudoers) | -- | -- | -- | -- | -- | -- |
| ensure_swap / remove_swap | `sudo -n dd bs=1048576 count=N if=/dev/zero of=<p>`, `chmod 600 <p>`, `mkswap <p>`, `swapon <p>`, `swapoff <p>`, `install -m 644 -o 0 -g 0 <tmp> /etc/fstab`, `rm -f -- <p>` (granted) | same, as root | `dd ...`, `chmod`, `swapon -aL`, `swapoff /dev/md99`, `mdconfig -d -u 99`, `install ... /etc/fstab`, `rm -f --` (granted) | refused unless root (it is) | `dd ...`, `chmod`, `swapctl -a/-d <p>`, `install`, `rm` (granted) | NA | NA |
| create/delete user/group | `useradd`/`groupadd`/`userdel`/`groupdel` -- no sudo, NO rule | same (absent from busybox) | `pw useradd/groupadd/userdel/groupdel` -- no sudo, NO rule | `useradd`/`groupadd`/`userdel`/`groupdel` | same as OpenBSD -- no sudo, NO rule | `dscl . create/delete ...`, `createhomedir -c -u` | `net user ... /add`, `net localgroup ... /add`, `/delete` |
| change_hostname | `sudo hostnamectl set-hostname <h>`, `sudo tee /etc/hostname`, `sudo hostname <h>` -- NO rules | same; needs sudo installed | `sudo hostname <h>` (NO rule), `sudo sysrc hostname=<h>` (granted), `sudo sed -i '' ... /etc/rc.conf` (granted) | `sudo hostname`, `sudo tee /etc/myname` -- sudo absent | `sudo hostname`, `sudo tee /etc/myname` -- NO rules | `sudo scutil --set ComputerName/LocalHostName/HostName` | `powershell Rename-Computer` |
| kill_process | in-process psutil signal -- needs a `kill` rule + code change | ok (root) | needs rule + code | ok | needs rule + code | ok | ok |
| resync_clock | refused when not root; would need `chronyc makestep`, `chronyd -q 'server <s> iburst'`, `systemctl restart systemd-timesyncd` (granted already), `ntpdate -b -u <s>`, `systemctl restart ntpd/ntp/ntpsec` (granted) | as root | refused; would need `ntpdate -b -u <s>`, `service ntpd restart` (service granted) | `rdate -ncv <s>` | refused; would need `ntpdate -b -u <s>`, `/etc/rc.d/ntpd restart` (granted) | `sntp -sS <s>` | `sc config w32time start= delayed-auto`, `net start w32time`, `w32tm /config /update`, `w32tm /resync /force` |
| deploy_files (fallback) | `sudo -n install -D -m M -o U -g G -- tmp dest`, `sudo -n install -p -m ... -- src dst` (granted) | direct write | same argv, granted, but `-D` breaks on BSD install (G-14) | direct write | same as FreeBSD | direct write | direct write |
| plan commands (`sudo: true`) | `sudo -n <argv>` -- must each be granted | none | `sudo -n <argv>` | none (root) | `sudo -n <argv>` | none | none |
| child-host listing | `sudo virsh list --all` (granted, no -n), `lxc list` (unprivileged; needs lxd group) | `sudo virsh ...` (sudo may be absent) | `sudo vm list` (NOT granted) | `sudo vmctl status` (sudo absent) | -- | -- | `sh -c` (absent; G-24) |
| collect_diagnostics | `journalctl`, `dmesg` (dmesg_restrict on Debian/Ubuntu), `tail /var/log/auth.log|secure` (root-only) -- all unprivileged, mostly empty | busybox | `ps --sort` etc. fail | same | same | same | `Get-WinEvent`, `Get-WmiObject` (works; no wmic) |

#### Collectors

Unprivileged platforms: Deb/Ubuntu, RHEL, Fedora, AL2023, SUSE, Arch
(sudoers in `installer/{ubuntu,centos,opensuse,arch}/`), FreeBSD
(`installer/freebsd/sysmanage-agent.sudoers`), NetBSD
(`installer/netbsd/sysmanage_agent.sudoers`). OpenBSD runs as root (doas file
exists for a future `_sysmanage` user). Alpine, macOS, Windows run as root /
SYSTEM.

| Collector | Linux (unprivileged) | FreeBSD | NetBSD | Present today? |
|---|---|---|---|---|
| Hardware identity | `cat /sys/class/dmi/id/{product_uuid,product_serial,board_serial}` | none (kenv) | `sysctl -n machdep.dmi.{system-uuid,system-serial,board-serial}` | Linux yes (7 lines each); NetBSD **missing** |
| Hardware health | `smartctl -j -H -A /dev/X`, `btrfs device stats`, `lvs`, `ipmitool sdr/sel elist` | `nvmecontrol logpage -p 2 nvmeN`, `smartctl ...`, `storcli`/`perccli`/`arcconf`, `ipmitool` | `bioctl`, `raidctl -s` | Linux yes (243 smartctl lines); FreeBSD/NetBSD **missing** and code does not escalate |
| Firewall status | `ufw status *` (yes), `firewall-cmd *` (yes, unused), `nft list ruleset`, `iptables -S`/`-L`, `ip6tables` | `pfctl -s info|rules`, `ipfw show`, `sysctl net.inet.ip.fw.enable` | `npfctl show`, `pfctl -s info|rules` | rules exist for pfctl/ipfw/npfctl/firewall-cmd but **code never uses sudo** except ufw; nft/iptables read rules **missing** (Alpine's broad `iptables *`, `nft *` are root anyway) |
| Compliance evidence | `sshd -T`, `auditctl -l`, `cat /etc/audit/auditd.conf`, `cat /etc/aide.conf` | `sshd -T` | `sshd -T` | yes (5 / 1 / 2 lines) |
| Malware scan | `/usr/sbin/sysmanage-malware-scan <kind>` | `/usr/local/sbin/...` | `/usr/pkg/sbin/...` | yes |
| Quarantine / restore | (needs a helper kind) | same | same | **missing** |
| kill_process | `kill -TERM|-KILL <pid>` | same | same | **missing** (FreeBSD only `pkill -x clamd`) |
| Hardware events | group `systemd-journal` (journal + `journalctl -k`) | devd socket access (?) | n/a (no source) | **missing** |
| Network discovery capture | `AmbientCapabilities=CAP_NET_RAW` (yes, all four units) | `/dev/bpf*` group access | `/dev/bpf` group access | FreeBSD/NetBSD **missing** |
| Facts listening_ports | none (/proc/net) | `sockstat -46l` | `sockstat -l` / `netstat -an` | **missing** |
| Storage sizes | none | read on `/dev/adaN` (operator) or use `geom disk list` | `disklabel`/`dkctl` | **missing** (or change approach) |

#### Backups

Packaged Linux agents (Ubuntu/Debian, RHEL, Fedora, openSUSE, Arch) run as
`sysmanage-agent` (installer/*/sysmanage-agent.service:9). Alpine (OpenRC initd sets no
command_user), OpenBSD (rc runs as root), macOS (presumed root) and Windows (LocalSystem)
need no rules. FreeBSD and NetBSD run as `sysmanage-agent` with sudo. Under systemd, Linux
install steps are wrapped in `nsenter --mount=/proc/1/ns/mnt --` (backup/host_mount.py:70).

- **backup_configure / backup_run / backup_restore (all roles)**:
  `install [-D|-d] -m MODE -o 0 -g 0 -- SRC DEST` (job files, keys, rules;
  backup_operations.py:378-395), `rm -f -- PATH`; Linux systemd:
  `systemctl --no-block start restate-job@<id>.<action>`, `systemctl show`
  (job_lifecycle_mixin.py:100, :181); non-systemd Linux / FreeBSD / NetBSD / OpenBSD / macOS:
  `restate run /etc/restate/jobs.d/<uuid>.<action>.conf` under detach.py or daemon(8)
  (job_runner.py:116-140).
- **Encrypted reads (keys)**: Linux `install` into /run/sysmanage-agent/backup-keys
  (key_files.py:223-237); BSD `mkdir -p -m 0755 /var/run/sysmanage-agent/backup-keys`,
  `mount -t tmpfs ...` (FreeBSD) / `mount_tmpfs -m 0755 -s 8M tmpfs ...` (NetBSD) /
  `mount_mfs -s 16384 swap ...` + `chmod 0755` (OpenBSD), `tee <key>`, `chmod 600 <key>`,
  `rm -f -- <keys>` (key_files.py:158-216, :245-252). NetBSD sudoers lacks `tee`
  (GAP 3); FreeBSD has all four (installer/freebsd/sysmanage-agent.sudoers:177-180).
- **Storage role**: `zfs create|mount|snapshot|destroy -r|set sharenfs`, `btrfs subvolume
  create|snapshot -r|delete`, `chattr +a/-a -i -R` (Linux), `setfacl -a 0 ...`
  (FreeBSD), `chown`, `chmod`, `restate init [--encrypt-to KEY] REPO`, `sync`,
  `find`; proxy service: `systemctl enable|start|restart|stop|disable restate-proxy.service`,
  `systemctl daemon-reload`, drop-in via `install`; FreeBSD `sysrc restate_proxy_user=...`,
  `sysrc restate_proxy_enable=YES|NO`, `service restate_proxy start|restart|stop|status`
  (proxy_mixin.py:316-374, equip.py:457-475). (exportfs/sharenfs are NFS, out of scope.)
- **equip_backup**: Ubuntu `add-apt-repository -y ppa:bceverly/restate`, `apt-get install
  -y restate nfs-common [restate-proxy]`; Debian `apt-get update`, `apt-get install -y
  ./restate-*.deb`; Fedora `dnf install -y dnf-command(copr)`, `dnf -y copr enable
  bceverly/restate`, `dnf install -y restate ...`; EL `dnf install -y ./restate-*.rpm`;
  openSUSE `zypper --non-interactive install --allow-unsigned-rpm ...`; Alpine `apk add
  nfs-utils`, `apk add --allow-untrusted ./restate-*.apk`; FreeBSD `pkg add -f
  /var/db/sysmanage-agent/equip/restate(-proxy)-V-freebsd-R-amd64.pkg`; OpenBSD (doas, root
  today) `/usr/sbin/pkg_add -D unsigned restate-V.tgz`; NetBSD `/usr/sbin/pkg_add [-U]
  restate-V-netbsd-R-amd64.tgz`; macOS `sudo -u <brew owner> -H brew install
  bceverly/tap/restate` or `/usr/sbin/installer -pkg FILE -target /`; Windows `msiexec /i
  FILE /qn /norestart` + Defender exclusion via PowerShell (av_exclusion.py:100-111).
  Air-gapped: `apt-get update/install`, `dnf install`, `zypper install`, `apk update/add
  [-u]`, `pkg install -y`, `pkgin -y install`, `/usr/sbin/pkg_add [-u]` (equip.py:213-246).
- **cloud_backup_enable / cloud kinds**: `zfs create <dataset>/cloud-photos[/icloud-<8hex>]`,
  `chown`, `chmod 750` (cloud_backup/operations.py); tools themselves run unprivileged in
  the agent's state dir.
- **offsite_cloud_run**: `zfs list` (unprivileged), `zfs snapshot`, `zfs send [-i]`,
  `zfs destroy <ds>@sysmanage-offsite-*`, `zfs receive -u`, `zfs create -p`
  (offsite_cloud/datasets.py:126-174, upload.py:51); granted on Linux
  (installer/ubuntu/sysmanage-agent.sudoers:573-575 plus `zfs create *`) and FreeBSD
  (installer/freebsd/sysmanage-agent.sudoers:211-216).
- **drill_probe**: `systemctl is-active -- UNIT` (unprivileged), `sudo -n sha256sum -- PATH`
  (drill_probe.py:59, :96).
- **check_backup_storage**: none (a TCP/TLS connection).


## (7) Unverified, and what would settle each


### A

- **Windows winget under LocalSystem.** Detection (`collection/update_detection_windows_packages.py:236`), install (`collection/update_detection_windows_install.py:50,81`), apply (`collection/update_detection_windows_apply.py:164`), repo add (`operations/windows_repository_operations.py:155`) and auto-detection (`collection/update_detection.py:249-251`, `where winget`) all call bare `winget`; only the catalog collector resolves the WindowsApps path (`collection/package_collector_base.py:151-165, 261-285`).  x13s (ARM64) evidence in comments says winget install ran, so it resolves there; a fresh x64 Windows Server / LTSC where App Installer is not provisioned for SYSTEM would fail.  Settle: run `check_updates` and an install on a fresh x64 VM under the service.
- **Windows Store apps in inventory** (`collection/software_inventory_windows.py:244`): `Get-AppxPackage` without `-AllUsers` as SYSTEM lists SYSTEM's packages only.  Settle: compare against `Get-AppxPackage -AllUsers` on a host.
- **Holds on macOS/Windows:** does `brew outdated` list pinned formulae, does `winget upgrade` list pinned packages, does `choco outdated` list pinned ones (it has `--ignore-pinned`, so probably yes = GAP)?  Settle: pin one package on each and run the scan.
- **Host-level GPG import on unprivileged agents** (GAP-A19): is `/opt/sysmanage-agent` writable by `sysmanage-agent` under `ProtectHome=true`, and what HOME does the FreeBSD/NetBSD account get (`pw useradd -h -`, NetBSD `useradd` without `-m`)?  And is "the agent's own keyring" what the server means by "host"?  Settle: run install_gpg_key without target on a deb, rpm, FreeBSD and NetBSD host.
- **update_agent on Debian, AL2023, SLES** (GAP-A30): is there a Debian apt repository, a COPR `amazonlinux-2023` chroot, an OBS SLES repo?  Settle: check the release job / repo list; `apt-cache policy sysmanage-agent` on a Debian host.
- **update_agent on Arch**: `makepkg --syncdeps` needs `base-devel` (fakeroot, debugedit) and a writable HOME for the `sysmanage-agent` account (`/nonexistent` per `installer/arch/sysmanage-agent.sysusers:4`).  Settle: run Update Agent on an Arch VM.
- **update_agent on NetBSD**: ROADMAP 28.16 already lists the `+BUILD_INFO` warning and an unproven `pkg_add -u`.  Settle: lab VM.
- **update_agent on Flatpak**: relies on the user unit's `ExecStartPre=-/usr/bin/flatpak update --user ...` (`installer/flatpak/sysmanage-service-install.sh:53`); a system-wide (`--system`) install is not updated by `--user`.  Settle: install system-wide and press Update Agent.
- **enable_package_manager on RHEL / AL2023 / SUSE**: snapd needs EPEL on EL, does not exist for AL2023, needs an extra OBS repo on openSUSE; does Flatpak exist in AL2023's repos?  Settle: try both managers on each.
- **add_third_party_repository on Debian**: `add-apt-repository` comes from `software-properties-common`, not installed by default on Debian and possibly dropped in Debian 13; PPAs are Ubuntu-specific.  Settle: Debian 12 and 13 VMs.
- **os_release_upgrade on Fedora 41+**: `dnf -y install dnf-plugin-system-upgrade` (`operations/system_control.py:355`) -- with dnf5 the system-upgrade command is built in and that package name may not resolve, which would fail the `&&` chain.  Settle: Fedora 42 VM.
- **GAP-A7 server side**: confirm the server does not translate `ubuntu-release` to `ubuntu_release` before sending apply.
- **Package sources on BSD/macOS/Windows** (GAP-A27): only matters if the 27.2 drill / clone-to-VM supports those OSes (backup fork's scope).
- **Disk preflight vs UI warning** (ROADMAP item): the agent floors are `MIN_FREE` 512 MB / root-split 128 MB / `/boot` 256 MB (`operations/update_disk_preflight.py:31-38`); the UI warns at 90 % used.  Agreement is a server/UI decision; the agent should report its floor so the UI can warn on the same number.
- **OpenBSD doas**: the agent runs as root today, so the doas rules (`installer/openbsd/files/sysmanage_agent.doas`) are untested; when `daemon_user=_sysmanage` is enabled, `_install_with_pkg` uses `doas` without `-n` (`collection/update_detection_bsd.py:605`) and `syspatch`/`sysupgrade` apply paths use no prefix at all (`:180-195`, `:674-690`).  Settle: run the OpenBSD agent as `_sysmanage` in the lab.
- **Dead code**: `operations/package_compliance_operations.py` (`evaluate_package_compliance`) is not in the handler map; nothing reaches it on any platform.  Settle: decide whether the server still expects agent-side evaluation.
- **restate_release_updates** cells follow `backup/equip.py:123-169`: no target for AL2023, Arch, SLES 15 / Leap 15, and BSDs only on amd64 (`BSD_MACHINES`, `:93`).  Those are equip gaps (backup fork's scope); listed here only because the scan inherits them.


### B

U-1. G-14 (BSD `install -D`): confirmed from install(1) semantics, not run.  Settle: on the FreeBSD lab box as sysmanage-agent, `sudo -n install -D -m 644 -o 0 -g 0 -- /tmp/x /usr/local/etc/x`.

U-2. Alpine reboot/shutdown: the root branch runs `shutdown -r +1` (system_control.py:42-46).  Busybox has no `shutdown` applet and Alpine's OpenRC ships `openrc-shutdown`; whether `/sbin/shutdown` exists on a stock Alpine is unconfirmed (the Alpine sudoers file grants it, which suggests someone saw it).  Settle: `ls -l /sbin/shutdown` on an Alpine VM; else use `reboot -d 60` / `openrc-shutdown -r +1`.

U-3. G-27: the exact argv of the Pro+ bhyve / LXD plans (engine side) -- check against the FreeBSD sudoers and decide which rules to add.  LXD on Linux: `lxc list` in the listing shell (child_host_reporter.py:67) runs unprivileged and needs the agent in the `lxd` group; nothing adds it (sudoers only allows `usermod -aG libvirt|kvm`).

U-4. execute_script on Alpine: `/bin/bash` is absent unless bash is installed, and `bash` is the default shell_type (script_operations.py:78) -- depends on which shell the server sends for Alpine.  Settle: check the server's shell picker for Alpine.

U-5. configure_network_discovery persistence: state_path() is `$HOME/.sysmanage-agent/network_discovery.json` (network_discovery_operations.py:53-60).  HOME is /nonexistent for the FreeBSD user (installer/freebsd/post-install.sh:16-17) and /opt/sysmanage-agent (root-owned?) under the Linux units (installer/ubuntu/sysmanage-agent.service, `Environment="HOME=/opt/sysmanage-agent"`).  The failure is caught (:138-143), so the toggle works but is lost on restart.  Settle: toggle, restart, read the file.

U-6. Fedora: whether the current release still ships `fips-mode-setup` (removed in RHEL 10; Fedora followed or is following).  Settle: `dnf provides fips-mode-setup` on Fedora 43.

U-7. sync_custom_metrics on NetBSD: pkgsrc Python installs `python3.12`, not `python3`, unless a `python3` link package is installed.  Settle: `which python3` on the NetBSD lab VM.

U-8. Flatpak network sweep / neighbor cache: the sweep itself is plain UDP (works with --share=network) but `ip -j neigh` / `arp` (network_neighbor_cache.py:139-160) may be absent from the runtime, and the sandbox's network namespace is the host's only with --share=network.  Settle: run in the Flatpak.

U-9. macOS Homebrew build: runs as the user (packaging/homebrew/sysmanage-agent.rb:94-109), so every root-needing command on the mac column fails there, and `sudo scutil` without `-n` would wait on a password.  The mac column above is the .pkg build.  Settle: decide whether the formula should document `sudo brew services start`.

U-10. SUSE swap: openSUSE/SLES default to btrfs root; whether /home is XFS depends on disk size in the installer's proposal.  ensure_swap works only when a candidate mount is ext4/xfs.

U-11. run_query_pack coverage per platform depends on the fact-table providers (fork C); marked W here because the command path itself has no platform branch.


### C

- **firewalld read unprivileged (RHEL, Fedora, SUSE)**: `firewall_collector.py:140-164`
  runs `firewall-cmd --state` / `--list-ports` without sudo although sudoers
  allow `firewall-cmd *`. Works if polkit lets any user call the FirewallD1
  info methods (the default "desktop" policy does; RHEL may ship the
  "server" policy choice). Settle: `sudo -u sysmanage-agent firewall-cmd
  --state` on EL9, Fedora server, SLES.
- **Strict snap OS info**: on Ubuntu hosts `/etc/os-release` is a symlink to
  `../usr/lib/os-release`, which inside a strict snap resolves to the core22
  base; the agent may report 22.04 on any host. Settle: run the strict snap
  on a 24.04 host and read the os_version_update.
- **Strict snap certificates / identity**: whether apparmor allows
  `/etc/ssl/certs` app dirs and `/sys/class/dmi/id/product_uuid` under
  hardware-observe. Settle on a host.
- **Alpine ClamAV "enabled"**: `antivirus_collection.py:413-462` tries rcctl,
  systemctl, then `service <name> status`; Alpine OpenRC may not provide a
  `service` wrapper. Settle: `which service` on Alpine 3.21.
- **Arch / minimal Fedora `which`**: see GAP 8; settle by checking a stock
  Arch install.
- **macOS time status**: `time_service.py:301-316` uses `systemsetup
  -getusingnetworktime`; recent macOS may require Full Disk Access even as
  root. Settle on macOS 15/26 as the LaunchDaemon.
- **OpenBSD host_metrics fullest disk**: `host_metrics_collection.py:83-99`
  filters on `fstype in _DISK_TYPES` ("ffs" is listed) and skips `ro`
  mounts; the roadmap says t480's fullest mount and free space come back
  empty. Either psutil's OpenBSD `disk_partitions` reports a different
  fstype/opts or the empty value is the update disk preflight (part A,
  `operations/update_disk_preflight.py`). Settle: run
  `python3 -c "import psutil;print(psutil.disk_partitions())"` on t480.
- **FreeBSD hardware events**: devd's `/var/run/devd.seqpacket.pipe`
  permissions decide whether the unprivileged agent can listen. Settle:
  `ls -l /var/run/devd*` on the lab box.
- **RHEL/Fedora/AL2023/SUSE kmsg**: whether `kernel.dmesg_restrict` is 0
  there (kernel leg works) or 1. Settle: `sysctl kernel.dmesg_restrict`.
- **Windows ARM64 osquery**: osquery publishes no Windows ARM64 MSI; the
  opt-in provider would not exist (native floor still works).
- **Alpine osquery**: osquery's Linux build is glibc; not on musl. Likely NA.
- **Flatpak hardware / sweep / custom metrics**: `/sys` is mounted ro and
  `--share=network` is set, so CPU/memory and a sweep probably work; the
  runtime may lack `lsblk`/`ip`. Settle in the Flatpak.
- **Flatpak FIPS**: `/proc/sys/crypto/fips_enabled` is the host kernel's, so
  probably correct.


### D

1. **Classic snap: PYTHONPATH leaks into child processes** --
   installer/ubuntu-snap/snapcraft.yaml:127 exports
   `PYTHONPATH=$SNAP/lib/python3.13/site-packages`; equip's `add-apt-repository` (host
   python3) and the cloud tools' `python3.1x -m venv` / `pip` inherit it unless the agent
   scrubs it (core/process_env.py only fixes HOME). Settle by running Equip and Enable iCloud
   backup on a classic-snap host; fix is to drop PYTHONPATH from the subprocess env. Marks
   the snap cells "?" for equip and cloud rows. (Cross-cutting: affects every subprocess
   the snap agent runs, not only backups.)
2. **Network mounts on Windows captures** -- the Windows host's mount table is read with
   `mount -p` (backup/self_backup.py:146-152, :168-171 via network_rules_mixin.py:38-45),
   which does not exist on Windows, so the table is empty and no network drive is excluded
   by the agent. Whether restate.exe itself skips mapped / UNC drives
   (`network_mounts.skips_network_mounts(features)`) settles it: check
   `restate features --json` on x13s for the native skip.
3. **drill_probe OS coverage** -- which OSes the 27.2 clone/drill flow can restore
   (restate `autoinstall --target vm` support). If only Linux distributions, GAP 14 shrinks
   to Alpine. Settle from restate's autoinstall docs.
4. **macOS agent account** -- backups assume root on macOS (no sudoers exists for macOS;
   `_privileged` falls back to `sudo -n`, backup_operations.py:313-317). Settle from the
   macOS .pkg's LaunchDaemon plist (UserName absent = root).
5. **NetBSD sudo command lookup** -- bare `mount_tmpfs` / `tee` names
   (key_files.py:166-167, :208) rely on sudo resolving them; NetBSD's non-root PATH lacks
   /sbin. Settle with `sudo -n mount_tmpfs ...` as sysmanage-agent on the netbsd lab VM (or
   use absolute paths in key_files).
6. **OpenBSD agent switched to `_sysmanage`** -- the rc script runs as root today
   (installer/openbsd/files/sysmanage_agent.rc:6, daemon_user commented out). If it is ever
   switched, the doas file has no rules for `restate run`, `tee`, `mount_mfs` or `install`
   with the backup paths, and backup_operations uses `sudo -n` not `doas`
   (backup_operations.py:313-317; only equip.py:286-287 knows doas). Latent.
7. **FreeBSD arm64 rclone** -- whether rclone publishes freebsd-arm64 (GAP 15).
8. **AL2023 with the EL9 rpm** -- GAP 4's fix needs a lab install of
   `restate-*.el9.x86_64.rpm` on AL2023.


### E

1. COPR chroots (EL10, AL2023) and OBS targets (SLES 15/16) actually build the agent: check the COPR project settings and OBS project meta - the repo does not record them.
2. Debian self-upgrade: whether repo.sysmanage.org serves an apt repo Debian hosts are configured with (scripts/build-apt-repo.sh exists); test `apt-get install --only-upgrade sysmanage-agent` on a Debian host installed from the .deb.
3. Pro+ deployment plans that set `sudo: true` (generic_deployment_plan.py:410): diff the engines' command strings per OS against section 2.
4. OpenBSD root agent: confirm no remaining code path needs doas while running as root (agent_self_upgrade._elevated:196-200 and swap_file.py:202 skip it for root; child_host_reporter and hostname_operations do not).
5. Strict snap: which collectors actually read what (certificates, users, packages) under system-observe - run the strict snap on a lab VM and diff its inventory against the .deb agent on the same host.
6. Flatpak: same diff on a desktop host (what /etc/os-release, /proc, package lists look like from inside).
7. macOS self-upgrade runner surviving the .pkg preinstall's `launchctl unload` (new session vs launchd process-group kill): prove old -> new on macbookair.
8. NetBSD on aarch64 / non-10.1: whether pkg_add refuses the hard-coded MACHINE_ARCH (E-9).
9. Windows 10 ARM64: whether NSSM (x64) runs at all (E-18); and Windows Server images with 8.3 names disabled (E-19).
10. Whether the winget job rewrites the whole stub (workflow:4710 builds a correct URL) or only seds the version (E-20).
