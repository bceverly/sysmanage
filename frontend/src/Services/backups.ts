// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Fleet backup with restate (Phase 24, Community).  Hosts capture into their
// own repository on the target and NEVER prune; the target's storage host
// seals each capture (a ZFS snapshot or a read-only btrfs snapshot) and only
// then prunes; it also checks the repository.  Restores always land in the agent's staging directory.

import axiosInstance from "./api";

export type BackupStatus =
  | "ok"
  | "incomplete"
  | "overdue"
  | "failed"
  | "running"
  | "waiting_window"
  | "never"
  | "not_equipped"
  | "disabled"
  | "no_policy";

/** Worst first -- the order the hosts table sorts by. */
export const BACKUP_STATUS_ORDER: BackupStatus[] = [
  "failed",
  "overdue",
  "incomplete",
  "not_equipped",
  "never",
  "running",
  "waiting_window",
  "disabled",
  "ok",
  "no_policy",
];

export type Coverage = "full" | "files_and_list" | "unsupported";
export type SealMode = "none" | "zfs_snapshot" | "btrfs_snapshot";
/** Worst first, as the server orders them. */
export type TargetWarning =
  | "no_storage_host"
  | "storage_not_equipped"
  | "seal_fs_mismatch"
  | "btrfs_not_subvolume"
  | "seal_stale"
  | "prune_stale"
  | "check_stale"
  | "not_sealed"
  | "fs_cannot_snapshot"
  | "fs_unchecked"
  | "storage_drive_failed"
  | "storage_drive_warning"
  | "storage_space_critical"
  | "storage_space_low"
  | "quota_near"
  | "quota_over"
  | "quota_blocked"
  | "proxy_not_set_up"
  | "nfs_retired"
  | "offsite_missing"
  | "offsite_uncovered"
  | "offsite_frozen"
  | "offsite_first_copy"
  | `audit_${string}`;

/** A dataset the cloud copy should hold but does not (2026-12-20). */
export interface OffsiteGap {
  name: string;
  bytes: number;
  reason?: "excluded" | "not_sent";
  bytes_sent?: number;
}

/** Is anything on a storage host backed up nowhere else? */
export interface OffsiteCoverage {
  state?: "unknown" | "covered" | "gaps" | "first_copy";
  /** ZFS pools the storage host reports (hardware health). */
  pools: string[];
  /** A cloud copy is set up and on. */
  copy: boolean;
  uncovered?: OffsiteGap[];
  first_copy?: OffsiteGap[];
  uncovered_bytes?: number;
  first_copy_bytes?: number;
}

/** One storage-audit finding summarized over the target's repositories. */
export interface StorageAuditEntry {
  level: "error" | "warning" | "ok";
  /** Affected hosts; empty for host-wide findings (restate-proxy, the
   *  service account). */
  hosts: string[];
  params: Record<string, unknown>;
}

/** The storage host's own health: its drives and the space under the path. */
/** How fast the target fills, and when it crosses its marks (Pro+ 24.6). */
export interface CapacityForecast {
  growth_bytes_per_day: number;
  days_to_low: number | null;
  days_to_critical: number | null;
  basis_days: number;
}

export interface StorageHealth {
  drives: { failed: string[]; warning: string[] };
  space: {
    mount_point: string;
    total_bytes: number;
    available_bytes: number;
    used_percent: number;
  } | null;
}

/** What the storage host last reported about the filesystem under the
 *  storage path; every field null until it has. */
export interface StorageFilesystem {
  type: string | null;
  mount_point: string | null;
  btrfs_subvolume: boolean | null;
  checked_at: string | null;
}

export interface StorageRunBrief {
  status: string;
  finished_at: string | null;
  message: string | null;
}

/** The storage side, when the storage host can run restate. */
export interface StorageStatus {
  policies: number;
  confirmed: number;
  last_seal: StorageRunBrief | null;
  last_prune: StorageRunBrief | null;
  last_check: StorageRunBrief | null;
  /** Host ids whose repository is behind on each storage job. */
  stale: Record<"seal_stale" | "prune_stale" | "check_stale", string[]>;
}

/** How hosts reach a target's storage (ROADMAP 25.5): restate-proxy, the only
 *  transport since 28.10.  ``nfs`` is a target left on NFS, which is sent
 *  nothing until it is switched (``retired``). */
export interface TargetTransport {
  transport: 'nfs' | 'proxy';
  /** Still on NFS, which SysManage no longer supports for backups. */
  retired?: boolean;
  /** On restate-proxy with no proxy address yet (a provider pool's target
   *  before the storage host is chosen): nothing is sent to its hosts. */
  pending?: boolean;
  proxy_host?: string;
  proxy_port?: number;
  proxy_pin_sha256?: string | null;
  proxy_ca?: boolean;
  url?: string;
  /** 25.5: the proxy's certificate, issued by the SysManage CA (null until
   *  the storage host has asked for one, or when a site CA is set). */
  certificate?: { expires: string; current: boolean } | null;
}

export interface TransportInput {
  transport: 'proxy';
  proxy_host?: string | null;
  proxy_port?: number | null;
  proxy_pin_sha256?: string | null;
  proxy_ca_pem?: string | null;
  remove_proxy_ca?: boolean;
}

/** Bandwidth by the hour through restate-proxy (25.7, Professional+). */
export interface ProxyBandwidth {
  /** restate-proxy's grant lines: "08-18 2MiB/s", "20MiB/s". */
  rules: string[];
  licensed: boolean;
  applied: boolean;
  reason?: 'unlicensed' | 'storage_too_old';
}

/** A tenant's quota on the operator's backup storage pool (multi-tenancy). */
export interface TargetQuota {
  quota_bytes: number | null;
  used_bytes: number | null;
  percent: number | null;
  /** ok, near, over (in the grace period), blocked; null without the engine. */
  state: "ok" | "near" | "over" | "blocked" | "unknown" | null;
  over_since: string | null;
  /** When new backups stop, while over the quota. */
  blocks_at: string | null;
  /** The plan's minimum snapshots every prune keeps. */
  min_keep_last: number | null;
  alert_percent: number;
  grace_days: number;
  metered_at: string | null;
}

export interface BackupTarget {
  transport?: TargetTransport;
  /** The operator's backup storage pool this target is on; its paths are the
   *  operator's.  Null for the tenant's own storage. */
  pool_id?: string | null;
  quota?: TargetQuota | null;
  proxy_bandwidth?: ProxyBandwidth;
  id: string;
  name: string;
  /** Where it is: a site, room or building (several targets, Enterprise). */
  location?: string | null;
  /** New host policies go to the default target unless they name another. */
  is_default?: boolean;
  /** How many host policies back up to it. */
  hosts?: number;
  /** The target this one copies off-site to (27.3), and the targets that
   *  copy into this one. */
  replica_target_id?: string | null;
  replica_target?: string | null;
  copies_from?: string[];
  /** Whether the off-site copy is immutable: append-only, and sealed there. */
  offsite_seal?: { append_only: boolean; sealed: boolean; mode: string; keep_days: number | null } | null;
  host_mount_point: string;
  storage_host_id: string | null;
  storage_hostname: string | null;
  /** The storage host's restate-proxy, as its agent last reported. */
  storage_restate_proxy_version?: string | null;
  storage_path: string | null;
  storage_reason: string | null;
  max_concurrent: number;
  max_concurrent_verify: number;
  seal_mode: SealMode;
  zfs_dataset: string | null;
  btrfs_snapshot_dir: string | null;
  /** Days the storage host keeps its seal snapshots (the newest always stays). */
  seal_keep_days?: number | null;
  /** Percent used at which the target warns, and warns critically (85 / 95). */
  space_low_percent?: number | null;
  space_critical_percent?: number | null;
  /** GB of restate write cache per host before it is flagged (20). */
  cache_budget_gb?: number | null;
  storage_fs: StorageFilesystem;
  storage_status: StorageStatus | null;
  storage_health?: StorageHealth | null;
  /** Pro+ capacity forecasting; null without the engine or enough history. */
  forecast?: CapacityForecast | null;
  storage_audit?: Record<string, StorageAuditEntry>;
  service_account?: string;
  warnings: TargetWarning[];
  /** What the off-site coverage warnings name; null when there are none. */
  offsite_coverage?: OffsiteCoverage | null;
  /** The target counts once on the dashboard's overdue-or-failed card. */
  problem: boolean;
  /** Snapshot signing (Pro+ 24.6): the signer's key, or null when off. */
  signing?: { fingerprint: string; since: string | null } | null;
}

export interface TargetInput {
  name: string;
  location?: string | null;
  host_mount_point: string;
  storage_host_id: string | null;
  storage_path: string | null;
  max_concurrent: number;
  max_concurrent_verify: number;
  seal_mode: SealMode;
  zfs_dataset: string | null;
  btrfs_snapshot_dir: string | null;
  /** Days the storage host keeps its seal snapshots (the newest always stays). */
  seal_keep_days?: number | null;
  /** Percent used at which the target warns, and warns critically (85 / 95). */
  space_low_percent?: number | null;
  space_critical_percent?: number | null;
  service_account?: string | null;
  cache_budget_gb?: number | null;
}

/** The host's network and automount points its backup leaves out, those
 *  an operator opted back in ("Also back up"), and whether restate itself
 *  leaves them out (native). */
export interface NetworkMounts {
  excluded: string[];
  kept: string[];
  native: boolean;
  /** What restate itself left out of the last capture (native), each with
   *  its filesystem type; absent until a capture reports it. */
  skipped?: { path: string; type: string }[];
}

export interface BackupPolicy {
  id: string;
  host_id: string;
  /** The target its repository is on. */
  target_id?: string;
  /** The SysManage server's own backup (25.9). */
  server_preset?: boolean;
  enabled: boolean;
  interval_hours: number;
  window_start_hour: number | null;
  keep_last: number;
  /** Grandfather-father-son (Pro+ to set, always honored): the newest
   *  snapshot of each of the last N days / ISO weeks / months; 0 = unused. */
  keep_daily?: number;
  keep_weekly?: number;
  keep_monthly?: number;
  /** ... and of the last N years (restate 2.2.0.12 on the storage host). */
  keep_yearly?: number;
  /** The storage host's restate honors a yearly count (it has reported in). */
  yearly_supported?: boolean;
  /** Pro+ scheduled verification: a full-read check every N days (0 = off). */
  verify_interval_days?: number;
  check_interval_days: number;
  quiesce: boolean;
  quiesce_with: string[];
  /** What the host's restate offers: "list" (browse), "status" (what changed), "cache". */
  abilities?: string[];
  /** Quiesce hooks the host's restate reports present (2.1+); null until reported. */
  available_hooks?: string[] | null;
  /** The host's network shares its backup leaves out; null until reported. */
  network_mounts?: NetworkMounts | null;
  /** restate path patterns kept although the built-in rules leave them out. */
  keep_paths: string[];
  /** restate path patterns left out of the backup (they win over keeps). */
  skip_paths: string[];
  estimate_bytes: number | null;
  repository_bytes: number | null;
  configured: boolean;
  storage_configured: boolean;
  /** The storage host has confirmed this policy's job files at least once:
   *  what Prepare storage needs (the server refuses it before). */
  storage_ready?: boolean;
  /** The storage host reports this repository has no export of its own yet:
   *  Prepare storage makes it. */
  needs_prepare?: boolean;
  restate_version: string | null;
  storage_restate_version: string | null;
  /** Pro+ backup_engine: the current repository's key (never the secret
   *  key) and the plain repository it replaced; null when not encrypted. */
  encryption?: {
    fingerprint: string | null;
    /** The kind of key new captures are sealed to (null: unknown). */
    key_kind?: 'post-quantum' | 'openpgp' | null;
    since: string | null;
    previous_repository: string | null;
  } | null;
}

export type PolicyInput = Pick<
  BackupPolicy,
  | "enabled"
  | "interval_hours"
  | "window_start_hour"
  | "keep_last"
  | "keep_daily"
  | "keep_weekly"
  | "keep_monthly"
  | "keep_yearly"
  | "verify_interval_days"
  | "check_interval_days"
  | "quiesce"
  | "quiesce_with"
  | "keep_paths"
  | "skip_paths"
> & {
  /** Its target (Enterprise for any but the default); omitted keeps the one
   *  it has, or gives a new policy the default. */
  target_id?: string | null;
};

export interface BackupProgress {
  phase?: string | null;
  paths?: number | null;
  read_bytes?: number | null;
  new_bytes?: number | null;
  total_bytes?: number | null;
  hook?: string | null;
  at?: string | null;
}

export interface BackupRun {
  id: string;
  policy_id: string;
  host_id: string;
  action: string;
  status: string;
  exit_code: number | null;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  snapshot: string | null;
  message: string | null;
  restate_version: string | null;
  requested_by: string | null;
  progress: BackupProgress | null;
  result: Record<string, unknown> | null;
  /** For a check: ``verified`` only after a full read; a keyless check is
   *  ``metadata_check_passed`` and must never read as verified. */
  check_label: "verified" | "changed" | "metadata_check_passed" | "metadata_changed" | null;
  /** A restore's staging directory; null for one into place. */
  staging_path?: string | null;
  /** A restore over the host's own files (24.9). */
  in_place?: boolean;
  /** What a package restore's script will do (Pro+ 24.6), from its plan. */
  package_summary?: PackageSummary | null;
}

/** The engine's reading of restate's ``restore --packages`` script. */
export interface PackageSummary {
  lines: number;
  apt: string[];
  apt_count: number;
  manual_count: number;
  auto_count: number;
  /** apt then removes what the snapshot did not have. */
  removes_unlisted: boolean;
  snaps: string[];
  flatpaks: string[];
  repository_keys: number;
  truncated: boolean;
}

/** One off-site copy of a host's repository (27.3, Enterprise to set up). */
export interface OffsiteCopy {
  id: string;
  target_id: string;
  target: string | null;
  newest_snapshot: string | null;
  /** Hours since the newest snapshot in the copy was taken. */
  lag_hours: number | null;
  /** Snapshots the source holds that the copy still lacks. */
  behind: number;
  bytes: number | null;
  /** Its grant names the source's token and its repository is made. */
  ready: boolean;
  /** A restore can come from it: the host's own read token is granted. */
  readable?: boolean;
  /** The snapshots the copy holds, oldest first. */
  snapshots?: string[];
  last_copy_at: string | null;
  last_copy_status: string | null;
  last_copy_error: string | null;
}

/** A host moving to another target with its backups (27.3): copy, check,
 *  then switch; or, after the switch, how long the old repository is kept. */
export interface BackupMove {
  id: string;
  status: 'copying' | 'verifying' | 'switched' | 'retiring' | 'failed';
  target: string | null;
  from_target: string | null;
  /** The host's snapshots, and how many are still to copy. */
  total: number;
  behind: number;
  bytes: number | null;
  error: string | null;
  switched_at: string | null;
  /** The old repository is kept until then; null: kept for good. */
  keep_until: string | null;
  /** A sealing old target: its old repository can be removed only from then. */
  removable_from?: string | null;
}

export interface BackupHost {
  host_id: string;
  /** What its agent last reported, with or without a policy (2026-12-04). */
  restate_version?: string | null;
  restate_proxy_version?: string | null;
  /** Off-site copies of its repository (27.3). */
  offsite?: OffsiteCopy[];
  /** Its move to another target, with its backups (27.3). */
  move?: BackupMove | null;
  fqdn: string;
  platform: string | null;
  platform_release: string | null;
  equipped: boolean;
  reason: string | null;
  coverage: Coverage;
  policy: BackupPolicy | null;
  status: BackupStatus;
  last_capture: BackupRun | null;
  /** The newest capture that produced a snapshot (ok, different, incomplete). */
  last_good_capture: BackupRun | null;
  last_check: BackupRun | null;
  /** Pro+ scheduled verification (null without a policy). */
  verification?: Verification | null;
  running: BackupRun | null;
  /** A bulk "Back up now" waiting for a free slot under the target's cap. */
  capture_requested: boolean;
  /** The pending capture is held by the host's maintenance window; shown
   *  as a note when the host is overdue or failed (otherwise the status is
   *  ``waiting_window``). */
  capture_held?: boolean;
  next_due: string | null;
  snapshot_count: number;
  /** Before a host's first good backup: does restate's estimate fit the
   *  target's free space?  Null when there is nothing to compare. */
  first_fit: FirstFit | null;
  /** The latest "Equip for backup" (the agent installing restate). */
  equip?: BackupEquipState | null;
  /** Why Equip for backup is not offered now -- equipped, agent_outdated,
   *  not_applicable, in_progress, or another not-equipped reason -- or null
   *  when it is. */
  equip_blocker?: string | null;
  /** Can this host reach the backup storage (its target's restate-proxy)?
   *  Null when not known yet, which never blocks. */
  reach?: BackupReach | null;
  /** Where its settings come from (Pro+ 24.6): its own policy (Configure)
   *  or a tag policy, by name and priority. */
  policy_source?: PolicySource;
  /** The SysManage server's own host (25.9): Configure opens the server's
   *  dialog, and an ordinary policy on it is flagged. */
  server_host?: boolean;
  needs_server_policy?: boolean;
}

export interface PolicySource {
  kind: "none" | "own" | "tag";
  id?: string;
  name?: string;
  priority?: number;
  /** On its own policy while a tag policy covers it: that tag policy,
   *  offered as "Use the tag policy". */
  tag_policy_available?: { id: string; name: string; priority: number };
}

export interface TagPolicyHandover {
  tag_policy: { id: string; name: string; priority: number };
  /** The host settings the tag policy replaces. */
  changes: { key: string; from: unknown; to: unknown }[];
  source?: PolicySource;
}

export interface BackupReach {
  reachable: boolean;
  /** The target's restate-proxy: its address and HTTPS port. */
  address: string;
  port: number;
  storage_fqdn: string | null;
  error: string | null;
  checked_at: string | null;
}

export interface BackupEquipState {
  status: "running" | "ok" | "failed";
  /** On failure: unsupported, no_release, download_failed,
   *  checksum_mismatch, signature_refused (macOS, 28.17), install_failed,
   *  no_answer. */
  reason: string | null;
  /** Running, but the command is queued behind the host's maintenance
   *  window; the hour to answer starts when it is sent. */
  held?: boolean;
  detail: string | null;
  installed: string | null;
  /** Windows: Microsoft Defender's process exclusion for restate after a
   *  good Equip -- added, present, blocked, failed or no_defender; null
   *  elsewhere (or an older agent). */
  defender_exclusion?: "added" | "present" | "blocked" | "failed" | "no_defender" | null;
  /** The other antivirus products: manual (the vendor's console) or
   *  not_supported.  Never changed by Equip.  A console vendor's entry
   *  (2026-12-02) also names its vendor and the executable to exclude. */
  antivirus_exclusions?: {
    product: string;
    status: "manual" | "not_supported";
    vendor?: "crowdstrike" | "sentinelone" | "sophos" | "trellix" | "symantec";
    exclude?: string;
  }[];
  requested_at: string | null;
  finished_at: string | null;
}

export interface FirstFit {
  estimate_bytes: number;
  available_bytes: number;
  fits: boolean;
  largest: { path: string; bytes: number }[];
}

export interface BackupOverview {
  /** The default target (null before one is set up). */
  target: BackupTarget | null;
  /** Every target, the default first (several are Enterprise). */
  targets?: BackupTarget[];
  hosts: BackupHost[];
  counts: Partial<Record<BackupStatus, number>>;
  restate_versions: string[];
  /** The SysManage server's own backup (25.9). */
  server?: ServerBackupStatus;
}

/** ok, no_good_backup (its policy has no good capture in time), no_policy
 * (its host found, no server policy), ordinary_policy (its host is backed up
 * as an ordinary host) or unknown (no host named as it is). */
export type ServerBackupState = 'ok' | 'no_good_backup' | 'no_policy' | 'ordinary_policy' | 'unknown';

export interface ServerBackupStatus {
  status: ServerBackupState;
  host_id: string | null;
  fqdn: string | null;
  host_status: BackupStatus | null;
  warn: boolean;
}

export interface ServerBackupPreset {
  quiesce: boolean;
  keep_paths: string[];
  skip_paths: string[];
  /** Never backed up, whatever the rules say: escrowed instead. */
  never_paths: string[];
}

/** Pro+: the server's own backup is encrypted to the break-glass escrow key. */
export interface ServerBackupEncryption {
  available: boolean;
  escrow_fingerprint?: string | null;
  encrypted?: boolean;
}

export interface ServerBackup extends ServerBackupStatus {
  candidates: { host_id: string; fqdn: string }[];
  preset: ServerBackupPreset | null;
  encryption?: ServerBackupEncryption;
}

export interface BackupSummary {
  configured: boolean;
  counts: Partial<Record<BackupStatus, number>>;
  attention: number;
  target_problem: boolean;
  total: number;
  /** Pro+: the break-glass key export is missing or older than a key. */
  escrow_stale?: boolean;
  /** The SysManage server has no good backup of its own (25.9). */
  server_unprotected?: boolean;
}

/** Break-glass escrow (Pro+ backup_engine, 24.6, 2026-11-03). */
export interface EscrowStatus {
  applies: boolean;
  encrypted_hosts: number;
  covered_hosts: number;
  stale_hosts: string[];
  signing_on: boolean;
  signing_stale: boolean;
  stale: boolean;
  last_export: { at: string | null; by: string | null; recipient: string | null; reason: string | null } | null;
  escrow_key: {
    fingerprint: string; uid: string | null; saved_at: string | null; saved_by: string | null; public_key: string;
  } | null;
  export_host_id: string | null;
}

export interface BackupSnapshot {
  id: string;
  name: string;
  created_at: string | null;
  bytes: number | null;
  new_bytes: number | null;
  unique_bytes: number | null;
  files: number | null;
  signed: boolean;
  /** The key the storage host signed it with (Pro+ 24.6), when signed. */
  signer?: string | null;
  gone_at: string | null;
}

export interface HostBackup extends BackupHost {
  target: BackupTarget | null;
  /** A storage host: per target it stores, what is backed up nowhere else. */
  offsite_coverage?: { target_id: string; target: string; codes: TargetWarning[]; detail: OffsiteCoverage }[];
}

export interface RestoreInput {
  snapshot: string;
  include: string[];
  exclude: string[];
  dry_run: boolean;
  acknowledge_unsigned: boolean;
  /** Over the host's own files rather than into staging. */
  in_place?: boolean;
  acknowledge_in_place?: boolean;
  /** The snapshot's packages put back first (Pro+ 24.6; in place only). */
  packages?: boolean;
  acknowledge_packages?: boolean;
  /** From the host's off-site copy, through that target's proxy (27.3). */
  offsite?: boolean;
}

const base = "/api/v1";

export const getBackupOverview = async (): Promise<BackupOverview> =>
  (await axiosInstance.get<BackupOverview>(`${base}/backups/overview`)).data;

export const getBackupSummary = async (): Promise<BackupSummary> =>
  (await axiosInstance.get<BackupSummary>(`${base}/backups/summary`)).data;

export const saveTarget = async (
  input: TargetInput,
  id?: string,
): Promise<BackupTarget> =>
  id
    ? (await axiosInstance.put<BackupTarget>(`${base}/backups/targets/${id}`, input)).data
    : (await axiosInstance.post<BackupTarget>(`${base}/backups/targets`, input)).data;

/** Every target in a line, the default first: for pickers. */
export interface TargetBrief {
  id: string;
  name: string;
  location: string | null;
  is_default: boolean;
  hosts: number;
  tag_policies: number;
}

export const listTargets = async (): Promise<TargetBrief[]> =>
  (await axiosInstance.get<TargetBrief[]>(`${base}/backups/targets`)).data;

/** Where new host policies go (Enterprise while there are several). */
export const setDefaultTarget = async (id: string): Promise<BackupTarget> =>
  (await axiosInstance.put<BackupTarget>(`${base}/backups/targets/${id}/default`)).data;

/** Copy every repository on a target off-site to another target, or stop
 *  (null).  Enterprise; stopping leaves the copies where they are. */
/** Stop a host's move to another target before it switches (any edition). */
export const cancelMove = async (id: string): Promise<void> => {
  await axiosInstance.post(`${base}/backups/moves/${id}/cancel`);
};

/** Remove a moved host's old repository now rather than at its keep date. */
export const removeOldRepository = async (id: string): Promise<void> => {
  await axiosInstance.post(`${base}/backups/moves/${id}/remove-old`);
};

/** Keep a moved host's old repository until someone removes it. */
export const keepOldRepository = async (id: string): Promise<void> => {
  await axiosInstance.post(`${base}/backups/moves/${id}/keep`);
};

export const setReplicaTarget = async (
  id: string,
  replicaTargetId: string | null,
): Promise<BackupTarget> =>
  (await axiosInstance.put<BackupTarget>(`${base}/backups/targets/${id}/replica`, {
    replica_target_id: replicaTargetId,
  })).data;

/** Switch how hosts reach the storage; every host's jobs are re-sent. */
export const setTransport = async (
  targetId: string,
  input: TransportInput,
): Promise<BackupTarget> =>
  (await axiosInstance.put<BackupTarget>(`${base}/backups/targets/${targetId}/transport`, input)).data;

/** Bandwidth rules for the target's proxy (Professional+; [] clears them). */
export const setProxyBandwidth = async (
  targetId: string,
  rules: string[],
): Promise<BackupTarget> =>
  (await axiosInstance.put<BackupTarget>(`${base}/backups/targets/${targetId}/proxy-bandwidth`, { rules })).data;

export const getHostBackup = async (hostId: string): Promise<HostBackup> =>
  (await axiosInstance.get<HostBackup>(`${base}/host/${hostId}/backup`)).data;

/** What "Use the tag policy" would change on this host (Pro+). */
export const previewTagPolicyHandover = async (hostId: string): Promise<TagPolicyHandover> =>
  (await axiosInstance.get<TagPolicyHandover>(`${base}/backups/host/${hostId}/use-tag-policy`)).data;

/** Hand a host on its own policy back to its tag policy, keeping its
 *  repository, keys and history (Pro+). */
export const handOverToTagPolicy = async (hostId: string): Promise<TagPolicyHandover> =>
  (await axiosInstance.post<TagPolicyHandover>(`${base}/backups/host/${hostId}/use-tag-policy`)).data;

export const savePolicy = async (hostId: string, input: PolicyInput): Promise<BackupPolicy> =>
  (await axiosInstance.put<BackupPolicy>(`${base}/host/${hostId}/backup-policy`, input)).data;

export const getServerBackup = async (hostId?: string): Promise<ServerBackup> =>
  (await axiosInstance.get<ServerBackup>(`${base}/backups/server`,
    { params: hostId ? { host_id: hostId } : {} })).data;

export const saveServerPolicy = async (hostId: string, input: PolicyInput): Promise<BackupPolicy> =>
  (await axiosInstance.put<BackupPolicy>(`${base}/backups/server-policy`, { ...input, host_id: hostId })).data;

export const deletePolicy = async (hostId: string): Promise<void> => {
  await axiosInstance.delete(`${base}/host/${hostId}/backup-policy`);
};

export const backupNow = async (hostId: string, action = "capture"): Promise<BackupRun> =>
  (await axiosInstance.post<BackupRun>(`${base}/host/${hostId}/backup-now`, { action })).data;

export interface BulkBackupResult {
  requested: number;
  started: number;
  waiting: number;
  skipped: { host_id: string; fqdn: string | null; reason: string }[];
}

/** "Back up now" for many hosts: started as the target's cap allows. */
export const bulkBackupNow = async (hostIds: string[]): Promise<BulkBackupResult> =>
  (await axiosInstance.post<BulkBackupResult>(`${base}/backups/backup-now`, { host_ids: hostIds })).data;

/** Have the host's agent install restate ("Equip for backup"); with
 *  `upgrade`, the newest restate over the one it has ("Repair or upgrade"). */
export const equipBackup = async (
  hostId: string, upgrade = false,
): Promise<{ command_id: string; equip: BackupEquipState | null }> =>
  (await axiosInstance.post<{ command_id: string; equip: BackupEquipState | null }>(
    `${base}/host/${hostId}/backup-equip`, upgrade ? { upgrade: true } : undefined,
  )).data;

export interface BulkEquipResult {
  requested: number;
  started: number;
  skipped: { host_id: string; fqdn: string | null; reason: string }[];
}

/** Equip for backup (or, with `upgrade`, Repair or upgrade restate) on many
 *  hosts; the rest come back with why. */
export const bulkEquipBackup = async (hostIds: string[], upgrade = false): Promise<BulkEquipResult> =>
  (await axiosInstance.post<BulkEquipResult>(`${base}/backups/equip`, { host_ids: hostIds, upgrade })).data;

export interface BulkSetupResult {
  requested: number;
  created: number;
  skipped: { host_id: string; fqdn: string | null; reason: string }[];
}

/** Give each picked equipped host without a policy the default policy. */
export const bulkSetupBackups = async (hostIds: string[], targetId?: string | null): Promise<BulkSetupResult> =>
  (await axiosInstance.post<BulkSetupResult>(`${base}/backups/setup`, { host_ids: hostIds, target_id: targetId ?? null })).data;

/** Ask the host's agent whether it can run restate now ("Check again"). */
/** Check again whether the host can reach the backup storage. */
export const checkBackupReach = async (hostId: string): Promise<{ command_id: string | null }> =>
  (await axiosInstance.post<{ command_id: string | null }>(`${base}/host/${hostId}/backup-reach`)).data;

export const recheckBackup = async (hostId: string): Promise<{ command_id: string }> =>
  (await axiosInstance.post<{ command_id: string }>(`${base}/host/${hostId}/backup-recheck`)).data;

/** Clear the Recent jobs list: finished jobs leave it (none are deleted). */
export const clearRuns = async (): Promise<{ cleared: number }> =>
  (await axiosInstance.post<{ cleared: number }>(`${base}/backups/runs/clear`)).data;

export const getRuns = async (
  params: { host_id?: string; action?: string; limit?: number; offset?: number } = {},
): Promise<{ total: number; runs: BackupRun[] }> =>
  (await axiosInstance.get<{ total: number; runs: BackupRun[] }>(`${base}/backups/runs`, { params }))
    .data;

export const getRun = async (runId: string): Promise<BackupRun> =>
  (await axiosInstance.get<BackupRun>(`${base}/backups/runs/${runId}`)).data;

export const getSnapshots = async (hostId: string): Promise<BackupSnapshot[]> =>
  (await axiosInstance.get<BackupSnapshot[]>(`${base}/host/${hostId}/backup-snapshots`)).data;

/** List one folder of a snapshot (restate 2.1.0.4 ``list``); poll the run. */
export const browseSnapshot = async (
  hostId: string,
  snapshot: string,
  path: string,
  offsite = false,
): Promise<BackupRun> =>
  (await axiosInstance.post<BackupRun>(`${base}/host/${hostId}/backup-browse`,
    offsite ? { snapshot, path, offsite } : { snapshot, path })).data;

/** What changed on the host since its newest snapshot (restate ``status``). */
export const backupChanges = async (hostId: string): Promise<BackupRun> =>
  (await axiosInstance.post<BackupRun>(`${base}/host/${hostId}/backup-changes`, {})).data;

export const restoreFiles = async (hostId: string, input: RestoreInput): Promise<BackupRun> =>
  (await axiosInstance.post<BackupRun>(`${base}/host/${hostId}/backup-restore`, input)).data;

/** What the next prune would keep and remove (Pro+ backup_engine; the
 *  server ports restate's own choice).  HTTP 402 without the engine. */
/** A repository's scheduled full-read verification (Pro+ 24.6). */
export interface Verification {
  interval_days: number;
  state: "off" | "verified" | "unverified" | "failed" | "running" | "waiting" | "interrupted";
  /** When an interrupted pass runs again (a restart cut it short). */
  retry_at?: string | null;
  last_good_at: string | null;
  last_status: string | null;
  last_at: string | null;
  last_message: string | null;
}

export interface RetentionPreview {
  kept: string[];
  removed: string[];
}

export const previewRetention = async (
  hostId: string,
  values: Pick<
    PolicyInput,
    "keep_last" | "keep_daily" | "keep_weekly" | "keep_monthly" | "keep_yearly"
  >,
): Promise<RetentionPreview> => {
  const params = new URLSearchParams({
    keep_last: String(values.keep_last),
    keep_daily: String(values.keep_daily ?? 0),
    keep_weekly: String(values.keep_weekly ?? 0),
    keep_monthly: String(values.keep_monthly ?? 0),
    keep_yearly: String(values.keep_yearly ?? 0),
  });
  const response = await axiosInstance.get(
    `${base}/host/${hostId}/backup-retention-preview?${params.toString()}`,
  );
  return response.data;
};

/** One file change between two snapshots (restate ``diff``). */
export interface DriftChange {
  // Open-ended: restate may add change codes; unknown ones render as given.
  change: "A" | "D" | "M" | (string & {});
  path: string;
  what?: string;
}

/** One package change (restate ``diff --packages``): Installed, Removed, Upgraded. */
export interface DriftPackage {
  change: "I" | "R" | "U" | (string & {});
  manager: string;
  name: string;
  arch?: string;
  from?: string;
  to?: string;
  files?: number;
}

export interface DriftEntry {
  from: string;
  to: string;
  status: "ok" | "failed" | (string & {});
  message: string | null;
  computed_at: string | null;
  added: number | null;
  deleted: number | null;
  modified: number | null;
  packages_changed: number | null;
  truncated: boolean;
  packages_truncated: boolean;
  changes: DriftChange[];
  packages: DriftPackage[];
  /** Changes left out as expected churn. */
  hidden: number;
}

export interface DriftTimeline {
  entries: DriftEntry[];
  hide_expected: boolean;
  expected: string[];
  path: string | null;
  ignore: string[];
  missing: { from: string; to: string }[];
  running: boolean;
}

/** The host's drift timeline (Pro+ backup_engine, 24.7).  HTTP 402 without it. */
export const getDriftTimeline = async (
  hostId: string, hideExpected = true, path?: string | null,
): Promise<DriftTimeline> =>
  (await axiosInstance.get<DriftTimeline>(`${base}/host/${hostId}/backup-drift`, {
    params: { hide_expected: hideExpected, ...(path ? { path } : {}) },
  })).data;

/** Compare two snapshots now (the newest and the one before by default). */
export const computeDrift = async (
  hostId: string, fromSnapshot?: string, toSnapshot?: string,
): Promise<BackupRun> =>
  (await axiosInstance.post<BackupRun>(`${base}/host/${hostId}/backup-drift/compute`, {
    from_snapshot: fromSnapshot ?? null, to_snapshot: toSnapshot ?? null,
  })).data;

/** The paths this host's timeline hides as expected churn. */
export const setDriftIgnore = async (hostId: string, patterns: string[]): Promise<{ ignore: string[] }> =>
  (await axiosInstance.put<{ ignore: string[] }>(`${base}/host/${hostId}/backup-drift/ignore`, { patterns })).data;

export const getEscrowStatus = async (): Promise<EscrowStatus> =>
  (await axiosInstance.get<EscrowStatus>(`${base}/backups/escrow`)).data;

/** Break-glass key export in every edition (2026-11-03): a lapsed license
 * never locks anyone out of their own encrypted backups. */
export interface BreakGlassInfo {
  available: boolean;
  encrypted_hosts: number;
  escrow_key_fingerprint: string | null;
}

export const getBreakGlassInfo = async (): Promise<BreakGlassInfo> =>
  (await axiosInstance.get<BreakGlassInfo>(`${base}/backups/break-glass`)).data;

/** The sealed export as a file: ``recipient_key`` omitted = the saved escrow key. */
export const exportBreakGlass = async (
  reason: string,
  recipientKey?: string,
): Promise<{ blob: Blob; name: string }> => {
  const response = await axiosInstance.post(
    `${base}/backups/break-glass`,
    { reason, recipient_key: recipientKey || undefined },
    { responseType: 'blob' },
  );
  const disposition = String(response.headers?.['content-disposition'] ?? '');
  const match = /filename="([^"]+)"/.exec(disposition);
  return { blob: response.data as Blob, name: match?.[1] ?? 'sysmanage-backup-keys.tar.asc' };
};
