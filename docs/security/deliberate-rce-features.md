# The deliberate remote-code-execution features

SysManage manages hosts, so some of its features run code or content an
operator chose as root (or SYSTEM on Windows) by design. This page lists
every such feature, with the controls around each one, as the code stands on
2026-12-17. Each statement was checked by reading the code. Citations use
`file:function`. A path with no repository prefix is in `sysmanage` (server)
or `sysmanage-agent` (agent), as its first directory shows (`backend/...` is
the server, `src/sysmanage_agent/...` and `installer/...` are the agent).
`proplus/` means `sysmanage-professional-plus/module-source/`.

Companion to [command-inventory.md](command-inventory.md), which lists every
command the agent accepts. Here, "28.3" means the open items in ROADMAP 28.3
(least privilege on the host, the signature model, the local allow-list).

## Controls common to every feature

**Command signatures.** Every command arrives as a `command` message, which
`src/sysmanage_agent/communication/command_guard.py:screen` checks.
- Once the agent holds `server_command_keys.json`, it refuses any command that
  is not signed for this host, has expired, or carries a nonce it has seen.
  The keys are announced under the pinned server identity.
- Before that, it obeys unsigned commands and logs a warning once an hour,
  unless the host sets `security.require_signed_commands: true`.
- Unsigned commands being allowed by default before key pinning is a 28.3
  item: "the signature model".

**The root helper.** On sudo-mode hosts (deb, rpm, SUSE, Arch, FreeBSD and
NetBSD), the root helper `sysmanage-agent-helper` re-checks the signature for
the operations that need root:
- `plan_step`, `plan_file` and `plan_removal` in `installer/common/agent-helper-plan`;
- `playbook` in `installer/common/agent-helper`.

The helper runs exactly the signed argv or file, once per nonce. Its rules
live in the root-owned `/etc/sysmanage-agent-helper.json`, and each section
can be turned off there (`plan_steps.enabled`, `playbooks`, ...). Root agents
(Alpine, OpenBSD, macOS) and Windows agents have no helper. There, the
command signature is the only gate.

**Host-side switches.** These are read only from the agent's own config file
(`src/sysmanage_agent/core/config.py`). No server message sets any of them,
and since 2026-12-17 no deployment may rewrite that file (finding 1).

| Setting | Default | Read by |
|---|---|---|
| `script_execution.enabled` | false | `src/sysmanage_agent/operations/script_approval.py:scripts_enabled` (fails closed: only a real yes is on) |
| `script_execution.security.require_approval` | false | `script_approval.py:check_script`, `check_plan`, `check_metrics` |
| `script_execution.max_timeout` | 3600 s | `src/sysmanage_agent/operations/script_operations.py:ScriptOperations.execute_script` |
| `config_management.enabled` | true | `core/config.py:is_config_management_enabled`, `operations/config_mgmt_operations.py:config_management_enabled` |
| `quarantine.allow_system_paths` | false | malware quarantine only; not an RCE feature |
| `security.require_signed_commands` | false | `command_guard.py:required` |

**Audit on the host.**
- `src/sysmanage_agent/core/agent_utils.py:MessageProcessor.handle_command`
  logs every command's type and its parameter names. It does not log the
  values, except for a short allow-list (`utils/log_redaction.py:describe_parameters`).
- Every log handler redacts secret-named pairs and PEM blocks
  (`log_redaction.RedactingFilter`), and diagnostics bundles are redacted.
- Refusals are logged at WARNING.
- The helper logs one syslog line (auth facility) for every decision it makes.
- Script runs are also recorded in the agent database's `script_executions`
  table, keyed by `execution_uuid`, so a duplicate run is refused.

**Audit on the server.** `backend/services/audit_service.py:AuditService`.
Which features write an entry, and when, is noted for each feature below.
Agent results are audited only for scripts
(`backend/api/handlers/infrastructure_handlers.py:_audit_script_result`).

**Four-eyes.**
- `backend/services/backup_four_eyes.py` holds requests of a registered
  *kind* for a second person.
  - Backup kinds: `restore`, `fleet_restore`, `fleet_rebuild`, `restore_to`,
    `rebuild`, `migrate`, `clone` and `gone_remove`.
- `backend/services/fleet_four_eyes.py` registers the fleet kinds:
  `fleet_command`, `fleet_shell`, `config_job`, `update_run`,
  `upgrade_profile`, `pm_repair`, `os_upgrade`, `antivirus_deploy`,
  `backup_equip`, `smart_install`, `clock_resync`, `host_reboot`,
  `host_shutdown`, `agent_update` and `otel_deploy`.
- Four-eyes is off by default for each tenant and needs the Enterprise
  `backup_ops_engine`.
- Fleet kinds hold only above the tenant's host threshold (default 10).
  `fleet_four_eyes.py:needs_approval` never holds one host.

## 1. Ad-hoc script execution (`execute_script`)

**What it does:** runs a script body the operator typed, under bash, sh, zsh,
ksh, PowerShell or cmd. The agent turns it into a deploy plan: write a 0700
temp file, run the interpreter on it, then remove it.
- On sudo-mode hosts it runs as the agent user, and the script itself can call
  `sudo -n` for the tools sudoers allows.
- It runs as root on Alpine, OpenBSD and macOS, and as SYSTEM on Windows.

**Who can send it:**
- `backend/api/scripts/routes_executions.py:execute_script` (POST
  `/scripts/execute`, one host) requires the RUN_SCRIPT role
  (`_require_run_script_user`).
- `_load_runnable_host` refuses an inactive host, and refuses a host that
  reports `script_approval_required`.
- The generic `/fleet/agent/{hostname}/command` route can also send it (see
  "Paths that reach these features" below).

**Four-eyes:** none. A script run is for one host, and no kind covers it.

**Host-side switch:**
- `script_approval.py:check_script`, called from
  `script_operations.py:ScriptOperations.execute_script`, refuses the script
  while `script_execution.enabled` is off.
- With `require_approval` on, it refuses a script that has no `approval_id`.
- `script_operations.py:_script_refusal` accepts only the six shells above,
  timeouts from 1 s to a day (capped at `max_timeout`) and bodies up to 1 MiB.

**Signing:** command signature only. The interpreter runs as the agent user,
through no helper.

**Refused regardless:** a duplicate `execution_uuid`
(`agent_utils.py:MessageProcessor._check_execution_uuid_processed`).

**Audit:**
- Server: an EXECUTE/SCRIPT entry when the script is sent. A
  SUCCESS/FAILURE entry when the result arrives, with stdout and stderr cut to
  8 KiB each (`_audit_script_result`).
- Host: the agent log as above, plus a `script_executions` row.

**Gaps:**
- The server does not check the host's reported `script_execution_enabled`
  before sending. Only the agent enforces it.
- The `approval_id` is not verified by the agent. In signed mode only the
  server can set it (28.3, signature model).

## 2. Saved, approved and scheduled scripts (Pro+ automation)

**What it does:** a saved script runs on one or more hosts, now or on a
schedule. The host receives `apply_deployment_plan` with `"kind": "script"`
and, when approved, the approval id
(`proplus/automation_engine/automation_scheduling.pxi`). It runs as in
feature 1.

**Who can send it:**
- The routes in `proplus/automation_engine/automation_engine.pyx` (scripts,
  execute, schedules, approvals approve/reject) are mounted by
  `backend/api/proplus_routes_mounts.py:mount_automation_routes`.
- **They check login, license and module only. No role is checked.**

**Four-eyes:** its own approval workflow.
- `automation_store.pxi:request_execution` holds a run when the script has
  `requires_approval` set, or when a target host requires approval.
- **`approve_execution` does not stop the requester approving their own run.
  No role is needed to approve.**
- `requires_approval` is a field of the saved script, which its author can
  turn off.

**Host-side switch:**
- `script_approval.py:check_plan` refuses a plan of kind "script" while
  `script_execution.enabled` is off.
- It also refuses one without an approval id when `require_approval` is on.

**Signing:** command signature. On sudo-mode hosts, a plan step that runs as
root goes through the helper's `plan_step`, exactly as signed.

**Audit:**
- Server: EXECUTE/SCRIPT when a run is requested. Approve and reject are
  logged as PERMISSION_CHANGE (`_make_automation_audit_log_fn`).
- No entry is written when the plan is actually sent.
- Host: as above.

**Gaps:**
- No role checks; self-approval is possible. See the findings at the end.
- An ad-hoc run that is not held appears never to be sent: only the scheduler
  and `dispatch_approved` call the sender.

## 3. Remote shell commands (`execute_shell`, /fleet)

**What it does:** runs a command string through `/bin/sh`, or `cmd.exe` on
Windows, in a working directory the server chooses, and returns the output
(`src/sysmanage_agent/operations/system_control.py:SystemControl.execute_shell_command`).
- It runs as the agent user.
- On sudo builds that user is close to root, through the broad package-manager
  sudo rules.

**Who can send it:**
- `backend/api/fleet.py:execute_shell_command` (POST
  `/fleet/agent/{hostname}/shell`) and `_perform_shell` (POST
  `/fleet/broadcast/shell`) require RUN_SCRIPT (`_require_role`).
- A federation coordinator can also send it (see below).

**Four-eyes:** broadcast shell commands are held as `fleet_shell` above the
threshold, by an approver with RUN_SCRIPT who is not the requester. A command
to a single host is never held.

**Host-side switch:**
- `agent_utils.py:MessageProcessor._handle_execute_shell` calls
  `script_approval.check_script`, so the command is refused while
  `script_execution.enabled` is off.
- On a host with `require_approval`, it is refused when it has no approval id.
  /fleet never sends one, so on such hosts shell is always refused.

**Refused regardless:** `src/sysmanage_agent/operations/shell_bounds.py`
refuses a timeout outside 1 s to a day, and a working directory that is not an
existing absolute directory. Each of stdout and stderr is kept to 16 MiB.

**Signing:** command signature only.

**Audit:**
- Server: **no entry** for a single-host shell command, or for a broadcast
  that is not held. `fleet.py` makes no AuditService calls. Held broadcasts
  are audited by `fleet_four_eyes._audit` on request and approval.
- Server: no entry for the result.
- Host: as above. The timeout error no longer echoes the command.

**Gaps:**
- No server audit.
- The breadth of the sudoers package rules (28.3, sudoers).

## 4. Command sequences (`execute_command_sequence`)

**What it does:** runs a list of steps in order. A step is a shell string, a
file deployment, or a `wait_condition` that polls a shell command
(`src/sysmanage_agent/operations/generic_deployment.py:GenericDeployment.execute_command_sequence`).
- Shell steps run as the agent user.
- On sudo-mode hosts, file steps go through the helper's `plan_file`.

**Who can send it:**
- `proplus/secrets_engine/secrets_trust.pxi:trust_request` sends it, as the
  fallback for CA trust on agents that do not report `refresh_ca_trust`.
  DEPLOY_CERTIFICATE role.
- `proplus/container_engine/container_service.pxi:create_container_with_plan`
  also builds one, but nothing calls it.

**Four-eyes:** none.

**Host-side switch:** `GenericDeployment._sequence_refusal` refuses the whole
sequence while `script_execution.enabled` is off, if it has any shell or
wait step. It does so before any step runs.
- `require_approval` is deliberately not consulted: a sequence carries no
  approval id, and it is a server-built feature command.

**Refused regardless:** `operations/sequence_bounds.py:steps_refusal`.
- At most 500 steps.
- Timeouts from 1 s to a day; wait intervals of at most an hour.
- Progress messages only of the two fixed types.

**Signing:** command signature. On sudo-mode hosts, a file step is also
re-checked by the helper.

**Audit:**
- Server: none (the secrets deploy route writes no entry).
- Host: as above.

## 5. Custom metrics (`sync_custom_metrics`)

**What it does:** stores a set of scripts and runs each as
`sh|bash|python3 -c <script>` on a cadence of at least 60 s, forever,
including after a restart
(`src/sysmanage_agent/operations/custom_metrics_operations.py`).

**Who can send it:**
- `proplus/observability_engine/custom_metrics.pxi:CustomMetricsService.sync_custom_metrics_for_hosts`.
- Every route handler (list, create, get, update, delete, tags, samples) calls
  `self.require_manage`, which checks MANAGE_CUSTOM_METRICS
  (`router_support.pxi:require_manage_custom_metrics`).
- The generated inventory reports "none found" for these routes because the
  check is inside the handler, not on the decorator.

**Four-eyes:** none.

**Host-side switch:** `script_approval.py:check_metrics` runs at sync and on
every scheduler tick.
- With `script_execution.enabled` off, nothing is stored or run, and stored
  metrics are dropped.
- With `require_approval` on, none run either, because metrics cannot be
  approved.

**Refused regardless:**
- At most 200 metrics, each script at most 64 KiB.
- 30 s per run, at most 8 running at once, output read to 64 KiB.

**Signing:** command signature.

**Audit:**
- Server: create, update and delete are audited once each, through
  `_make_observability_audit_log_fn`. Every action is logged as
  EXECUTE/HOST.
- Host: as above, plus the error detail cut to 1024 characters.

## 6. Configuration management (`apply_config_profile`)

**What it does:** applies one of the following.
- An Ansible playbook against localhost.
- A DSC v3 document (Windows).
- An execution spec for Puppet, Salt, Chef and similar: engine binary, argv,
  files, stdin and environment.

All of these are arbitrary code by nature.
- On sudo-mode hosts, Ansible runs as root through the helper `playbook` op.
- Spec engines run as the agent user.
- Everything runs as root or SYSTEM on root agents and Windows.

**Who can send it:** `backend/services/config_mgmt_dispatch.py:queue_apply`,
from these routes:
- POST `/hosts/{host_id}/config-management/apply`
  (`backend/api/config_mgmt_runs.py:apply_config_profile`): RUN_SCRIPT.
- Drift remediation (`config_mgmt_drift.py:remediate_drift`,
  `config_mgmt_remediation.py:repair_finding`): RUN_SCRIPT.
- Advisor proposal approval (`advisor.py:approve_proposal`): RUN_SCRIPT.
- Job template launch (`config_mgmt_jobs.py:launch_template`): RUN_SCRIPT.
- The assignment tick (`config_mgmt_assignment_tick.py:run_one_tick`).
  Assignments are created with EDIT_SCRIPT, not RUN_SCRIPT
  (`config_mgmt_profiles.py:create_assignment`).

**Four-eyes:** job template launches are held as `config_job` above the
threshold. When approved, `_perform_approved_launch` refuses (409) if the
profile or template has changed since the request. Nothing else is held.

**Host-side switch:** `config_management.enabled`.
- It is a separate switch: `script_execution.enabled` does not cover
  profiles.
- It is **on when absent**, so existing installs keep working.
- When off, `ConfigMgmtOperations.apply_config_profile` refuses every profile
  (`config_management_off`), and the capability report shows the command as
  `turned_off_on_host`.
- On sudo-mode hosts, the helper's `playbooks.signed: true` additionally
  requires a signed envelope, or a playbook from a root-owned directory the
  host lists.

**Refused regardless:**
- `operations/config_mgmt_spec.py:validate` refuses loader, interpreter and
  shell-startup environment variables (LD_*, PATH, PYTHON*, ANSIBLE_*PATH and
  others).
- `config_mgmt_locator.py:find_engine` replaces argv[0] with a known engine
  binary.
- Spec files are confined to a 0700 workdir.
- Profiles and specs at most 1 MiB, at most 64 spec files, timeouts from 1 s
  to 4 h.

**Signing:** command signature. On sudo-mode hosts, Ansible runs as root only
through the helper's signature check.

**Audit:**
- Server: an EXECUTE/HOST entry from the apply route (without the profile
  body), and from held job launches.
- Since 2026-12-17 also from drift remediation, finding repair, advisor
  approval and unheld job launches (`dispatch_audit.audit_sent`).
- **No entry** for the assignment tick or results.
- Host: as above.

**Gaps:**
- The switch is on by default.
- Assignments need only EDIT_SCRIPT (FIXED 2026-12-17: RUN_SCRIPT too).
- Missing server audit entries (FIXED 2026-12-17, except results and the
  assignment tick).

## 7. Deployment plans and file deployment (`apply_deployment_plan`, `deploy_files`)

**What it does:**
- A plan installs packages, writes files, runs argv commands (optionally with
  `sudo`), changes services and removes packages
  (`operations/generic_deployment_plan.py`).
- `deploy_files` writes files with any path, mode (up to 07777) and owner
  (`operations/generic_deployment.py:GenericDeployment.deploy_files`).
- Plans are the carrier for most server features: antivirus, firewall,
  child hosts, content lifecycle, NTP, image mode, scripts (feature 2) and
  others.

**Who can send it:** dozens of server routes, each behind its own feature
role. See the `apply_deployment_plan` row of command-inventory.md.
- No route takes an arbitrary plan from the operator, except the Pro+
  `/v1/virt` routes (feature 10).
- `deploy_files` is sent only by the Pro+ secrets engine (DEPLOY_CERTIFICATE,
  DEPLOY_SSH_KEY).
- `proplus/fleet_engine` `/v1/fleet/bulk` and `/rolling` accept
  `apply_deployment_plan` and `deploy_file` operations with login only. They
  record the operation in memory and dispatch nothing today.

**Four-eyes:** only through the feature that builds the plan: antivirus
deploy, backup equip, smartmontools install, package-manager repair, the
clock resync.

**Host-side switch:**
- **None for plans that are not marked as scripts.**
  `script_approval.py:check_plan` holds only `"kind": "script"`.
- On sudo-mode hosts, the helper's `plan_steps.enabled` and
  `plan_removals.enabled` (root-owned) can turn off root steps and root
  files entirely, and `deny_prefixes` can add protected paths.

**Refused regardless:**
- The agent's own trust configuration and state, on every platform
  (`src/sysmanage_agent/operations/protected_paths.py`, from the one list in
  `backup/agent_trust.py:deploy_protected`): its settings, certificate store,
  sudo and doas rules, the helper's rules, state and programs, the snaps'
  settings, and its database and state directories (on Windows the settings
  and store files in `%ProgramData%\SysManage`, `%ProgramData%\sysmanage-agent`
  and `agent.db`). A `deploy_files` entry, a plan's file, a sequence's
  `deploy_file` step, or a plan command naming one of them (or, for a tool
  that changes a whole tree or places a file into a directory, a directory
  above one) is refused before anything runs.
- The helper's `DENY` list (`installer/common/agent-helper-plan`): /proc,
  /sys, /dev, /boot, sudoers and doas, the helper's rules and state, and its
  `AGENT_TRUST` copy of the list above (a test holds the copies equal), for
  `plan_file`, `plan_step` arguments and `plan_remove`.
- The helper's tools are limited to `PLAN_TOOLS`.
- Package names go through `operations/package_name_guard.py:package_name_problem`.
- Service names go through `core/service_manager.py:valid_service_name`.
- At most 1000 entries per plan list; 256 files and 64 MiB per deploy.
- Command timeouts from 1 s to a day.

**Signing:** command signature. On sudo-mode hosts, every root step and file
must be in the signed envelope, exactly, once.
- On root agents and Windows there is no per-step check: every argv runs as
  root or SYSTEM, and every file path is writable.

**Audit:** per feature on the server. On the host, the agent log, the helper
syslog, and the in-flight plan journal.

**Gaps (28.3, root-agent and signature model):**
- No path confinement on root agents.
- The helper uses a deny list rather than an allow list.
- FIXED 2026-12-17: the agent and the helper refuse a deployment that
  writes, moves over, removes or re-owns the agent's config, certificate
  store, rules or state (finding 1). Still open (28.3): what a shell string,
  a relative path, an archive's contents or a program's own logic
  (`systemd-run`, an Ansible playbook) does is not parseable in general.

## 8. Package install (and "install from a URL")

**What it does:** installs packages by name with the host's package manager,
as root, via sudo rules or the helper (`snap_install`).
- `install_package`: `collection/update_detection.py:UpdateDetector.install_package`.
- `install_packages`: `operations/package_operations.py`.

**Who can send it:**
- POST `/packages/install/{host_id}`
  (`backend/api/packages_operations.py:install_packages_operation`):
  ADD_PACKAGE.
- POST `/fleet/agent/{hostname}/install-package` (`fleet.py:install_package`):
  ADD_PACKAGE.
- Advisory install and cleanup reinstall: ADD_PACKAGE, plus
  APPLY_SOFTWARE_UPDATE for advisories.

**Four-eyes:** none for package installs on one host or a list of hosts.
`smart_install` covers the smartmontools fleet install only.

**Install from a URL is refused.** `package_name_guard.py:package_name_problem`
refuses:
- any `scheme://` or a fetch scheme without the slashes (`_URL`);
- a package file by extension (`_PACKAGE_FILE`: .rpm, .deb, .apk, .msi, .exe,
  .nupkg, .snap and others);
- a `/` for managers whose names never contain one;
- a leading `-`, `.` or `/`, and `..`.

Both install paths call it. Managers are limited to `INSTALL_MANAGERS`, and
names follow `--` where the manager supports it. There is no install-by-URL
feature in the server API or UI. The URL-based downloads that do exist are
inside child-host creation (feature 10).

**Host-side switch:** none. Which packages may be installed is the feature
itself.

**Refused regardless:** at most 2000 entries per list.
`operations/package_removal_guard.py:protected_package` protects sudo,
ssh, python, the kernel meta packages and sysmanage itself from *removal*.

**Signing:** command signature.

**Audit:**
- Server: the `/packages/install` route audits on send, with the package
  list.
- `/fleet/agent/{hostname}/install-package` writes an entry since
  2026-12-17 (`dispatch_audit.audit_sent`).
- No entry for results.
- Host: as above.

**Gaps:** the server leaves `package_names` unchecked and trusts a
client-supplied `requested_by`, which is recorded in the audit details.

## 9. Third-party package sources (`add_third_party_repository`)

**What it does:** adds a package source the server names: a PPA or deb line,
a COPR, a zypper repository, an apk or pacman entry, a FreeBSD pkg repository,
a pkgin URL, a Homebrew tap, or a choco or winget source. Packages from that
source are then installed as root by feature 8.

**Who can send it:**
- POST `/hosts/{host_id}/third-party-repos`
  (`backend/api/third_party_repos.py:add_third_party_repository`):
  ADD_THIRD_PARTY_REPOSITORY.
- Default repositories (`default_repositories.py:apply_repository_to_host`):
  ADD_DEFAULT_REPOSITORY, also applied on host approval.

**Four-eyes:** none. **Host-side switch:** none. On sudo-mode hosts, the
helper's `repository_files.directories` limits where repository files go.

**Refused regardless:** `operations/bsd_repository_changes.py:freebsd_add`
refuses `file://` URLs and names that would override the official FreeBSD
repositories.

**Audit:** server entries from `third_party_repos.py` and
`default_repositories.py` (AuditService) on send; host as above.

**Gap:** an unsigned FreeBSD pkg repository is accepted (28.3, signature
model).

## 10. Child-host creation (VMs, containers, WSL)

**What it does:** creates a VM, LXD container, WSL instance, bhyve or vmm
guest on a parent host, through Pro+ engine deploy plans. The plans carry
first-boot code that runs as root in the new guest:
- cloud-init `runcmd` (`proplus/.../cloudinit_a.pxi:_build_cloudinit_runcmd_block`);
- preseed or autoinstall late-commands, and the FreeBSD bootstrap script;
- Windows autounattend `RunSynchronousCommand` and a first-boot script
  (`windows_unattend.pxi:_win_first_boot_commands`);
- LXD `lxc exec sh -c` steps.

The `create_child_host` agent command itself is a stub.

**Who can send it:**
- POST `/host/{host_id}/virtualization/create-child`
  (`backend/api/child_host_virtualization.py:create_child_host_request`):
  CREATE_CHILD_HOST, checked on the main database. It refuses an inactive or
  unprivileged parent, a wrong platform and a name already in use.
- The guest's agent install commands come from the engine's table, or else
  from `ChildHostDistribution.agent_install_commands`, which CONFIGURE_CHILD_HOST
  edits (`child_host_crud.py`).
- **The Pro+ `/api/v1/virt/*` routes (`proplus/virtualization_engine/router.pxi`)
  check login, license and module only.**
  - `kvm/{host}/create` takes `agent_install_commands`, `agent_config_yaml`
    and `agent_msi_url`.
  - `kvm/{host}/storage/download` writes a URL's content as root to a new
    absolute `dest_path` on the parent.
- `POST /api/v1/containers/create` checks only that the user exists. It
  sends the stub.

**Four-eyes:** none.

**Host-side switch:** none on the parent. Creation plans are not marked as
scripts, so `script_execution.enabled` does not apply.
- FIXED 2026-12-17 in the open-source server: the guest config from
  `backend/api/child_host_creation_dispatch.py:_build_agent_config_yaml` has
  `script_execution.enabled: false`. The Pro+ engine builders still turn it on
  (`container_service.pxi`, `cloudinit_a.pxi`, `bhyve.pxi`, `vmm_linux_a.pxi`).

**Signing:** command signature. On sudo-mode parents, root steps go through
the helper's `plan_step`.

**Audit:**
- Server: "Child host creation requested" on send. The `/v1/virt` routes audit
  on send through `_make_virtualization_audit_log_fn`.
- No entry for the result, the container route, or distribution edits.
- Host: as above.

**Gaps:**
- Login-only `/v1/virt` routes.
- No parent-side switch.
- The guest is born with scripts enabled by the Pro+ engine builders (the
  open-source builder was fixed 2026-12-17).

## 11. CA trust deployment (`deploy_files` + `refresh_ca_trust`)

**What it does:** writes a CA certificate into the OS anchor directory, then
runs the OS's fixed trust command. The CA then vouches for any TLS peer on
the host, which is equivalent to code trust for package and update downloads.

**Who can send it:** POST `/api/v1/secrets/deploy-certificates`
(`proplus/secrets_engine/secrets_engine.pyx`): DEPLOY_CERTIFICATE.
- `secrets_trust.pxi:trust_request` sends `refresh_ca_trust` when the agent
  supports it.
- Otherwise it sends the `execute_command_sequence` fallback (feature 4),
  which needs `script_execution.enabled`.

**Four-eyes:** none. **Host-side switch:** none for the typed command.

**Refused regardless:** `operations/ca_trust.py:anchor_problem` requires an
absolute, normalized regular file directly in this OS's anchor directory,
with no link on the path. The command and its arguments are fixed per OS.
OpenBSD and NetBSD are refused.

**Signing:** command signature. On sudo-mode hosts, the file write goes
through the helper's `plan_file`.

**Audit:**
- Server: **none**, on send or on result.
- Host: as above.

**Gap:** `secret.filename` is only length-checked on the server
(`backend/api/secrets/models.py`) and is joined into the destination path
(`secrets_trust.pxi:_join`). See the findings.

## 12. Ubuntu Pro attach (`ubuntu_pro_attach`)

**What it does:** runs `pro attach --no-auto-enable -- TOKEN` as root, then
enables esm-infra, esm-apps and livepatch. This subscribes the host to
Canonical's package streams.

**Who can send it:**
- POST `/host/{host_id}/ubuntu-pro/attach`
  (`backend/api/host_ubuntu_pro.py:attach_ubuntu_pro`) and `/enroll`
  (`ubuntu_pro_settings.py:enroll_hosts_in_ubuntu_pro`): ATTACH_UBUNTU_PRO.
- Automatically, with no operator, via
  `backend/services/ubuntu_pro_auto_attach.py:consider`. This runs only when
  auto-attach is on and a master key is set, once per host.

**Four-eyes:** none. **Host-side switch:** none.

**Refused regardless:** `operations/ubuntu_pro_operations.py:valid_pro_token`
accepts one word starting with an alphanumeric character, run as an argv,
never through a shell.

**Audit:**
- Server: an EXECUTE entry for attach, enroll and auto-attach since
  2026-12-17 (without the token), and changes to the master key.
- Host: as above. The token is redacted from logs, but is visible in the
  process list while `pro` runs.

## 13. Restore onto a host (`backup_restore`)

**What it does:** restate restores files from one of the host's snapshots,
as root.
- By default it restores into a staging directory.
- With `in_place`, it restores over `/`.
- With `packages`, it reinstalls the snapshot's repositories, keys and
  packages.

**Who can send it:** POST `/host/{host_id}/backup-restore`
(`backend/api/backups.py:backup_restore`): RESTORE_FILES.
- `package_restore.check` requires the Pro+ backup engine, in-place mode and
  `acknowledge_packages`.
- `allow_unverified` is never taken from the caller. It is computed as "not
  signed", and a real restore of an unsigned snapshot needs
  `acknowledge_unsigned`, or it gets 409
  (`backups_restore_flow.perform`).
- Fleet restores: POST `/backups/fleet-restores`, RESTORE_FILES.

**Four-eyes:**
- `restore` holds in-place restores that are not dry runs.
- `fleet_restore` and `fleet_rebuild` hold fleet restores.

**Host-side switch:** none.

**Refused regardless:** `src/sysmanage_agent/backup/agent_trust.py:restore_excludes`
leaves out the agent's own trust configuration on every in-place restore:
- its config file and certificate store;
- its sudoers and doas files;
- the helper's rules, state and programs.

The job is built and checked by `backup/job_builder.py:build_restore_job`,
`job_validation.check_snapshot` and `key_files.check_keys`.

**Audit:**
- Server: audited on hold, approval and perform (with `approved_by` and
  `unsigned_acknowledged`).
- No entry for the result.
- Host: as above, plus restate's own job log.

**Gaps (28.3, restore trust model):**
- Restoring over other system paths in place.
- `allow_unverified` is a plain server flag at the agent.
- An agent-owned staging directory is written by root.
- The fleet-restore approval payload omits `allow_unsigned`, `in_place` and
  `exclude`, so the approver cannot see them.

## 14. Restore onto another host, and clone to a VM (`backup_run` transfer / clone)

**What it does:**
- `transfer` restores a *whole* snapshot of another host over `/` of this
  host, as root, from a proxy URL, token and CA the server sends
  (`backup/transfer.py:job`).
- `clone` has the storage host prepare a VM install seed from a snapshot. The
  new VM restores it on first boot under a new identity
  (`backup/clone.py`, `clone_mixin.py`, plus `first-boot.sh`).

**Who can send it:**
- POST `/host/{host_id}/backups/restore-to`
  (`backend/api/backups_recovery.py:restore_to`, `services/backup_transfer.py:perform`):
  RESTORE_FILES, plus REBOOT_HOST or SHUTDOWN_HOST for those source actions.
  It needs `acknowledge_overwrite`, and `acknowledge_unsigned` for an
  unsigned snapshot (`backup_transfer.check`).
- Clone: POST `/host/{host_id}/backups/clone`, RESTORE_FILES and
  CREATE_CHILD_HOST.
- Rebuild: RESTORE_FILES.

**Four-eyes:**
- `restore_to` holds restore-to.
- `clone` holds clone, or `migrate` with `fresh_capture`.
- `rebuild` and `migrate` hold rebuild.

**Host-side switch:** none. A transfer needs no local backup policy.

**Refused regardless:**
- `agent_trust.restore_excludes`, as in feature 13.
- Network configuration excluded by default.
- `clone.py` validates the run id, snapshot, name, MAC, proxy URL and trust,
  and limits the seed size.
- The clone's restore leaves out the source's machine-id, SSH host keys and
  agent database.

**Audit:**
- Server: audited on hold, approval and start ("Restore onto another host
  started").
- Host: as above.

**Gaps (28.3, transfer trust model):**
- The server can overwrite any file outside the excluded set.
- Clone has no unsigned-snapshot acknowledgment, unlike restore and
  restore-to.

## 15. Remote terminal (planned)

**Not built.** No PTY or terminal handler exists in the agent or the server.
When built, it must meet the same bar as the features above:
- off unless the host's own config turns it on;
- approval where it exists;
- audit on both sides;
- no server message able to turn the local switch on.

## Paths that reach these features

- **`generic_command`** (`agent_utils.py:MessageProcessor._dispatch_command`)
  unwraps up to four levels and re-dispatches to any handler. Every host-side
  check above is in the handler, so wrapping does not bypass it.
- **`/fleet/agent/{hostname}/command`, `/fleet/broadcast/command` and
  `/fleet/platform/{p}/command`** (`backend/api/fleet.py`) need RUN_SCRIPT,
  and send any command type, including `execute_script` and `execute_shell`.
  - This skips the scripts route's `script_approval_required` refusal. The
    agent still refuses unapproved scripts.
  - Broadcasts are held as `fleet_command` above the threshold.
  - No audit entry unless held.
- **Federation:** `proplus/federation_controller_engine/federation_routes_admin.pxi`
  POST `/commands/dispatch` checks login only. It is logged in
  `FederationAuditLog`, not AuditService.
  - At the site, `backend/services/federation_actuation_service.py`
    (`_FEDERATED_COMMAND_MAP`, which also passes any literal command type
    through) sends it, including `execute_script`, `execute_shell` and
    `install_package`. With no target list, it goes to every active host.
  - The only gates are the coordinator's bearer token and the host-side
    switches.

## Not listed as deliberate RCE

- **`update_agent`:** installs the agent from the repository in the host's
  own config. The server cannot choose the source.
- **`install_gpg_key`:** public keys only.
- **Malware quarantine and restore:** they move existing files.
- **`create_host_user`:** account management. The helper's `host_changes`
  section limits home roots.

Each of these is in command-inventory.md with its review notes.

## Summary

| # | Feature | Server role (sender) | Four-eyes | Host-side switch (default) | Server audit | Host audit |
|---|---|---|---|---|---|---|
| 1 | Ad-hoc script (`execute_script`) | RUN_SCRIPT | none (single host) | `script_execution.enabled` (off); `require_approval` | send + result | log, `script_executions` |
| 2 | Saved / approved / scheduled scripts (Pro+) | **none (login only)** | own approval; self-approval possible | `script_execution.enabled` (off); `require_approval` | request, approve/reject; not on send | log, helper syslog |
| 3 | Shell (`execute_shell`) | RUN_SCRIPT; federation login only | `fleet_shell` above N hosts | `script_execution.enabled` (off); refused under `require_approval` | **none** unless held | log |
| 4 | Command sequences | DEPLOY_CERTIFICATE (sole live sender) | none | `script_execution.enabled` for shell/wait steps | **none** | log, helper syslog |
| 5 | Custom metrics (Pro+) | MANAGE_CUSTOM_METRICS | none | `script_execution.enabled` (off); none run under `require_approval` | create/update/delete | log |
| 6 | Config management | RUN_SCRIPT; assignments EDIT_SCRIPT | `config_job` above N hosts | `config_management.enabled` (**on**); helper `playbooks.signed` | apply route and held launches only | log, helper syslog |
| 7 | Deploy plans / `deploy_files` | per feature | per feature | none (helper `plan_steps` sections on sudo hosts) | per feature | log, helper syslog, plan journal |
| 8 | Package install (URL refused) | ADD_PACKAGE | none | none | `/packages/install` only | log |
| 9 | Third-party package sources | ADD_THIRD_PARTY_REPOSITORY | none | none (helper repository directories) | on send | log, helper syslog |
| 10 | Child-host creation | CREATE_CHILD_HOST; **`/v1/virt` login only** | none | none; Pro+ builders give the guest scripts on | send only | log, helper syslog |
| 11 | CA trust | DEPLOY_CERTIFICATE | none | none | **none** | log, helper syslog |
| 12 | Ubuntu Pro attach | ATTACH_UBUNTU_PRO; automatic | none | none | **none** | log (token redacted) |
| 13 | Restore onto a host | RESTORE_FILES | `restore`, `fleet_restore`, `fleet_rebuild` | none | hold, approve, perform | log, restate |
| 14 | Restore-to / clone to VM | RESTORE_FILES (+ CREATE_CHILD_HOST for clone) | `restore_to`, `clone`, `migrate`, `rebuild` | none | hold, approve, start | log, restate |
| 15 | Remote terminal | planned | planned | planned (off by default) | planned | planned |

## Findings from this review

1. **FIXED 2026-12-17. The local switch can be turned on by the server.**
   - The helper's built-in `DENY` list (`installer/common/agent-helper-plan`)
     does not include `/etc/sysmanage-agent.yaml` or the certificate store
     `/etc/sysmanage-agent/` (which holds `server_command_keys.json`).
     So a signed `deploy_files` or plan file or step can rewrite the agent's
     config, including `script_execution.enabled` and
     `security.require_signed_commands`.
   - On root agents and Windows, any unmarked plan can do the same.
   - `backup/agent_trust.py` already names the right paths for restores. The
     helper should deny the same set.
   - Until then, a host owner can add them to `plan_steps.deny_prefixes`.
   - Fix: `backup/agent_trust.py:deploy_protected` is the one list (plus the
     agent's database and state). The agent refuses it in `deploy_files`,
     plan files and commands and sequence `deploy_file` steps
     (`operations/protected_paths.py`, `sequence_bounds.file_spec_refusal`,
     `generic_deployment_plan._protected_refusal`), on root agents, sudo
     hosts and Windows alike. The helper keeps an `AGENT_TRUST` copy in
     `agent-helper-plan` and `agent-helper-files` for `plan_file`,
     `plan_step` arguments and `plan_remove`
     (`tests/test_deploy_protected_paths.py`, `test_agent_helper_plan.py`,
     `test_agent_helper_files.py`). A shell string, a relative path or a
     program's own logic stays a 28.3 item.
2. **FIXED 2026-12-17. Pro+ automation routes check no role**
   (`proplus/automation_engine/automation_engine.pyx`).
   - The approver can be the requester (`automation_store.pxi:approve_execution`).
   - The author controls `requires_approval`.
   - Fix: creating, editing and deleting scripts need ADD_SCRIPT, EDIT_SCRIPT
     and DELETE_SCRIPT; running, canceling, approving, rejecting and
     scheduling need RUN_SCRIPT (`_default_role_checker`, fails closed).
     `approve_execution` refuses the requester, and for a scheduled run the
     schedule's creator. A run is held when the current script, the version
     picked or the target host (`script_approval_required`) asks for
     approval, so picking a version saved before approval was turned on no
     longer skips it. There is no tenant-wide approval policy to add. The
     plugin hides Approve and Reject without RUN_SCRIPT.
3. **FIXED 2026-12-17. Pro+ `/api/v1/virt/*` routes check no role.** They
   accept first-boot commands, and a root download to any new path on the
   parent.
   - Fix: every route needs the child-host role for what it does: create,
     image download, zvol and guest provisioning CREATE_CHILD_HOST; delete
     DELETE_CHILD_HOST; start, stop, restart their own roles; networks
     CONFIGURE_CHILD_HOST (list VIEW_CHILD_HOST); safe reboot
     STOP_CHILD_HOST, plus REBOOT_HOST unless `skip_reboot`, and its restore
     START_CHILD_HOST. First-boot commands run only in the new guest, so
     CREATE_CHILD_HOST is their gate.
   - The image download takes `https://` only and puts a plain file name in
     `/var/lib/libvirt/images`; guest-provisioning files go to
     `/var/lib/sysmanage/provisioning/<name>` and the safe-reboot list to
     `/var/lib/sysmanage/<name>.txt` (`provisioning.pxi:_confined_file_path`).
   - The KVM lifecycle route read `plan["steps"]` and answered 500 on every
     call; it reads `plan["commands"]` now.
4. **FIXED 2026-12-17. Federation `/commands/dispatch` checks no role.** The
   site passes any command type to every host.
   - Fix: `federation_admin_handlers.pxi:_dispatch_role` asks for the role
     the per-host route needs (reboot REBOOT_HOST, updates
     APPLY_SOFTWARE_UPDATE, packages ADD_PACKAGE, scripts and shell
     RUN_SCRIPT, content view sync MANAGE_CONTENT_LIFECYCLE) and RUN_SCRIPT
     for any other command type. The dispatch was already in the federation
     audit log (`command_dispatched`).
5. **FIXED 2026-12-17. Secret filenames are not checked** (`backend/api/secrets/models.py`).
   `plain_filename_problem` now refuses `/`, `\`, `.`, `..` (also inside a
   name), a leading `-` and control characters with a 422, on create and
   update (`tests/test_secret_filename_validation.py`).
   `../` reaches the destination path in `secrets_trust.pxi:_join`.
   - FIXED 2026-12-17 in the engine (defense in depth):
     `secrets_trust.pxi:_join` refuses a name that is empty, `.` or `..`,
     holds `/`, `\`, NUL or another control character, or `:` on Windows.
6. **FIXED 2026-12-17 in the open-source server. Missing server audit entries:**
   `backend/services/dispatch_audit.py:audit_sent` now writes an EXECUTE
   entry (names only, never bodies or tokens) for every `/fleet` route and
   unheld fan-out, drift remediation, finding repair, advisor approval,
   unheld job launches, Ubuntu Pro attach, enroll and auto-attach, and
   `/fleet/agent/{hostname}/install-package`; child-host distribution edits
   write SETTING entries. Still open: the Pro+ routes
   (`/api/v1/secrets/deploy-certificates`, `/deploy-ssh-keys`,
   `/api/v1/containers/create`), config results, assignment-tick and
   scheduled-template runs. The list as found:
   - every `/fleet` route when not held;
   - drift remediation, finding repair and advisor approval;
   - unheld config job launches and config results;
   - CA trust and secrets deploys (FIXED 2026-12-17: an EXECUTE/HOST entry
     per SSH-key or certificate deploy that went out, naming the secrets);
   - Ubuntu Pro attach, enroll and auto-attach;
   - `/fleet/agent/{hostname}/install-package`;
   - `/v1/containers/create` (FIXED 2026-12-17: create, action and network
     write an entry, and now need CREATE_CHILD_HOST, the action's own
     child-host role, and CONFIGURE_CHILD_HOST; they checked only a login);
   - child-host distribution edits.
7. **FIXED 2026-12-17. Config-management assignments need only EDIT_SCRIPT**
   (`backend/api/config_mgmt_profiles.py:create_assignment`). It now needs
   EDIT_SCRIPT and RUN_SCRIPT. So do scheduled job templates
   (`config_mgmt_jobs.py:create_template`, `update_template`) and remediation
   rules with `auto_apply` (`config_mgmt_remediation.py:create_rule`,
   `update_rule`), which also run unattended.
8. **FIXED 2026-12-17. Clone has no unsigned-snapshot acknowledgment.**
   `POST /host/{id}/backups/clone` refuses (409) a snapshot that is not
   signed unless `acknowledge_unsigned` is set, as restore and restore-to
   do (`backup_clone.py:refuse_unsigned`); the dialog has the checkbox. A
   migration's fresh capture and the scheduled drills (an isolated sandbox
   the drill's owner set up) are not asked.
9. **FIXED 2026-12-17 (open-source server). Child-host guests are created
   with `script_execution.enabled: true`.** `_build_agent_config_yaml` now
   writes `false`; nothing in creation or enrollment runs a script on the
   guest. The Pro+ engine builders (`container_service.pxi`,
   `cloudinit_a.pxi`, `bhyve.pxi`, `vmm_linux_a.pxi`) write `false` too
   (FIXED 2026-12-17).
10. **FIXED 2026-12-17. Misdocumented agent settings:** the example configs,
    `sysmanage-agent-system.yaml` (whose sample also had `enabled: true`, now
    `false`) and the docs' configuration page now show only enforced
    settings and say `allowed_shells` is reported, not enforced; the unread
    getters are gone; `features.script_execution` is removed; the agent
    reports the normalized value (`core/config.py:is_script_execution_enabled`).
    - `script_execution.allowed_shells` is only reported to the server
      (`enabled_shells`). The agent enforces its fixed `SUPPORTED_SHELLS`.
    - `script_execution.max_concurrent`, `user_restrictions.*`,
      `security.restricted_paths` and `security.audit_logging` are read by
      nothing that enforces them.
    - The Windows example config documents them as controls, and says
      `require_approval` "queues" scripts. The agent refuses them instead.
    - The Linux example configs (ubuntu, centos, opensuse) carry
      `features.script_execution: true`, which the agent never reads. A
      reader may take it for the switch.
    - Registration and heartbeat report the raw `script_execution.enabled`
      value, not the normalized one the agent enforces.
11. **The Pro+ automation ad-hoc execute route appears never to send a run
    that is not held.**
12. **Stale docstrings** in `proplus/container_engine/container_service.pxi`
    describe a fallback to `execute_command_sequence` that no longer exists
    (FIXED 2026-12-17: they say it is a legacy reference nothing calls).
    The custom-metrics audit records every action as EXECUTE/HOST (FIXED
    2026-12-17: create, update and delete are now CREATE, UPDATE and DELETE on
    SCRIPT, `proplus_routes_mounts.py:_make_observability_audit_log_fn`).
13. **The command-inventory generator misses handler-level role checks.** For
    example, custom metrics show "none found".
