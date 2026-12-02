// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Fleet cleanup policies (ROADMAP 27.8 S5, Pro+): scheduled cleanup of old
// kernels, unneeded packages and package caches per host group, rolled out
// fleet by fleet, and the fleet report of reclaimable space.

import axiosInstance from './api.js';

const BASE = '/api/v1/cleanup-policies';

export interface CleanupStageInput {
  uid?: string;
  name: string;
  tag_id: string;
  soak_hours: number;
}

export interface CleanupPolicyInput {
  name: string;
  enabled: boolean;
  tag_id: string | null;
  cron: string;
  mode: 'apply' | 'report';
  keep_kernels: number;
  remove_orphans: boolean;
  clean_caches: boolean;
  never_remove: string[];
  rollout_enabled: boolean;
  rollout_max_failure_pct: number;
  rollout_stages: CleanupStageInput[];
}

export interface CleanupPolicy extends CleanupPolicyInput {
  id: string;
  next_run: string | null;
  last_run: string | null;
}

export interface CleanupRolloutHost {
  host_id: string;
  hostname: string | null;
  plan_status: string | null;
  plan_error: string | null;
  reclaimable_bytes: number | null;
  cache_bytes: number | null;
  planned: number;
  approved: number | null;
  held: { name: string; reason: string }[];
  apply_status: string | null;
  apply_error: string | null;
  removed: number;
  cache_status: string | null;
}

export interface CleanupRolloutStage {
  name: string;
  remaining?: boolean;
  status: string;
  host_ids: string[];
  hosts: CleanupRolloutHost[];
  counts?: { hosts?: number; cleaned?: number; failed?: number; in_flight?: number; proving?: number; other?: number };
  soak_until?: string | null;
  forced?: boolean;
  resumed_by?: string;
}

export interface CleanupRollout {
  id: string;
  policy_id: string | null;
  policy_name: string;
  mode: 'apply' | 'report';
  status: string;
  stage_index: number;
  stages: CleanupRolloutStage[];
  started_at: string | null;
  completed_at: string | null;
  halt_reason: string | null;
  halt_detail: { culprits?: string[] };
  ended_by: string | null;
  end_reason: string | null;
}

export interface FleetReportHost {
  host_id: string;
  hostname: string | null;
  as_of: string | null;
  packages: number;
  old_kernels: number;
  orphans: number;
  package_bytes: number | null;
  cache_bytes: number | null;
  total_bytes: number;
  measured: boolean;
}

export interface FleetReport {
  hosts: FleetReportHost[];
  total_bytes: number;
  package_bytes: number;
  cache_bytes: number;
  old_kernels: number;
  orphans: number;
  hosts_measured: number;
  hosts_unmeasured: number;
}

export const cleanupPoliciesService = {
  async list(): Promise<CleanupPolicy[]> {
    return (await axiosInstance.get(BASE)).data;
  },
  async create(body: CleanupPolicyInput): Promise<CleanupPolicy> {
    return (await axiosInstance.post(BASE, body)).data;
  },
  async update(id: string, body: CleanupPolicyInput): Promise<CleanupPolicy> {
    return (await axiosInstance.put(`${BASE}/${id}`, body)).data;
  },
  async remove(id: string): Promise<void> {
    await axiosInstance.delete(`${BASE}/${id}`);
  },
  async run(id: string): Promise<CleanupRollout> {
    return (await axiosInstance.post(`${BASE}/${id}/run`)).data;
  },
  async rollouts(limit = 10): Promise<CleanupRollout[]> {
    return (await axiosInstance.get(`${BASE}/rollouts`, { params: { limit } })).data;
  },
  async resume(id: string, reason: string): Promise<CleanupRollout> {
    return (await axiosInstance.post(`${BASE}/rollouts/${id}/resume`, { reason })).data;
  },
  async cancel(id: string, reason: string): Promise<CleanupRollout> {
    return (await axiosInstance.post(`${BASE}/rollouts/${id}/cancel`, { reason })).data;
  },
  async report(policyId?: string): Promise<FleetReport> {
    const params = policyId ? { policy_id: policyId } : {};
    return (await axiosInstance.get(`${BASE}/report`, { params })).data;
  },
};
