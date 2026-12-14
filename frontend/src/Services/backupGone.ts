// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Backups of hosts that are gone (ROADMAP 28.24, every edition): repositories
// left on storage by deleted hosts, long-silent hosts with backups, and
// repositories a scan found that nothing owns -- with their off-site status
// and a safe removal or a removal anyway, carried out by the storage host.

import axiosInstance from './api';

const base = '/api/v1';

export type GoneReason = 'deleted' | 'policy' | 'silent' | 'found';
export type GoneStatus =
  | 'kept' | 'awaiting_approval' | 'confirming' | 'removing' | 'removed' | 'failed' | 'absent';
export type OffsiteState = 'all' | 'newest' | 'some' | 'none' | 'unknown';
export type GoneBlock = 'busy' | 'held' | 'needs_agent' | null;

export interface GoneOffsite {
  state: OffsiteState;
  copy: boolean;
  dataset: string | null;
  covered: number;
  total: number;
  until: string | null;
  lock_verified: boolean | null;
  excluded?: boolean;
  // The host's copies on other targets, still on storage (27.3): each
  // snapshot they hold counts toward a safe removal like the cloud copy.
  copies?: GoneCopy[];
}

export interface GoneCopy {
  target_id: string;
  target: string | null;
  repo_dir: string;
  covered: number;
}

export interface GoneHold {
  id: string;
  snapshot: string;
  owner: string;
  reason: string;
  placed_by: string;
  placed_at: string | null;
}

export interface GoneEntry {
  id: string;
  kind: 'gone' | 'silent';
  reason: GoneReason;
  host_id: string | null;
  fqdn: string | null;
  confirm_name: string;
  target_id: string;
  target: string | null;
  repo_dir: string;
  repository_path: string | null;
  encrypted: boolean | null;
  confirmed: boolean | null;
  // The gone record this one is a copy of (an off-site copy on another target).
  copy_of?: string | null;
  // restate protect guards it (protected snapshots or an append-only top).
  protected?: boolean | null;
  host_short_id?: string | null;
  grants?: string[];
  snapshot_count: number | null;
  oldest_at: string | null;
  newest_at: string | null;
  newest_snapshot: string | null;
  bytes: number | null;
  last_seen: string | null;
  since: string | null;
  holds: GoneHold[];
  offsite: GoneOffsite;
  status: GoneStatus;
  removal: {
    mode: 'safe' | 'anyway' | null;
    requested_by: string | null;
    finished_at: string | null;
    message: string | null;
    bytes_freed: number | null;
  } | null;
  allowed: { blocked: GoneBlock; safe: boolean; anyway: boolean };
}

export interface GoneTarget {
  id: string;
  name: string;
  abilities: { list: boolean; destroy: boolean };
  scan: {
    id: string;
    status: string;
    queued_at: string | null;
    finished_at: string | null;
    found: number | null;
    unowned: number | null;
    message: string | null;
    // restate could not read some directory: the list may be incomplete.
    partial?: boolean;
    leftovers?: number;
  } | null;
}

export interface GoneOverview {
  threshold_days: number;
  expiry_days: number;
  safe_rule: 'all' | 'newest';
  four_eyes: boolean;
  needs: { restate: string | null; agent: string | null };
  repositories: GoneEntry[];
  silent: GoneEntry[];
  targets: GoneTarget[];
}

export const getGoneBackups = async (): Promise<GoneOverview> => {
  const data = (await axiosInstance.get<Partial<GoneOverview>>(`${base}/backups/gone`)).data ?? {};
  // A server too old for this route answers something else: show nothing.
  return {
    threshold_days: data.threshold_days ?? 30,
    expiry_days: data.expiry_days ?? 30,
    safe_rule: data.safe_rule ?? 'all',
    four_eyes: data.four_eyes ?? false,
    needs: data.needs ?? { restate: null, agent: null },
    repositories: Array.isArray(data.repositories) ? data.repositories : [],
    silent: Array.isArray(data.silent) ? data.silent : [],
    targets: Array.isArray(data.targets) ? data.targets : [],
  };
};

export const saveGoneSettings = async (
  thresholdDays: number, safeRule: 'all' | 'newest', expiryDays?: number,
) =>
  (await axiosInstance.put(`${base}/backups/gone/settings`,
    { threshold_days: thresholdDays, safe_rule: safeRule, expiry_days: expiryDays ?? null })).data;

export const removeGoneBackups = async (
  entry: GoneEntry, mode: 'safe' | 'anyway', confirmName?: string,
): Promise<{ status: string; request_id?: string }> => {
  const path = entry.kind === 'silent'
    ? `${base}/backups/gone/silent/${entry.host_id}/remove`
    : `${base}/backups/gone/${entry.id}/remove`;
  return (await axiosInstance.post(path, { mode, confirm_name: confirmName ?? null })).data;
};

export const scanTargetRepositories = async (targetId: string) =>
  (await axiosInstance.post<{ id: string; status: string }>(
    `${base}/backups/targets/${targetId}/repository-scan`)).data;
