// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Recovery at scale (ROADMAP 27.2): a host's backup running somewhere else.
// Restore onto another enrolled host (Community), rebuild over PXE and
// migrate to new hardware (Enterprise), every recovery's progress, and
// automated restore drills (Enterprise).

import axiosInstance from './api';

const base = '/api/v1';

export interface HostSheet {
  fqdn: string;
  os?: string;
  cpu?: string | null;
  cpus?: number | null;
  memory_mib?: number | null;
  disks: { name: string; mount?: string | null; size_gib?: number | null }[];
  nics: { name: string; mac?: string | null; ipv4?: string | null; up?: boolean | null }[];
}

export interface RestoreToOptions {
  available: boolean;
  refusal?: string | null;
  refusal_text?: string | null;
  snapshots?: string[];
  targets?: { id: string; fqdn: string; sheet: HostSheet; boot_unlock: boolean }[];
  source?: HostSheet;
}

export interface RestoreToRequest {
  snapshot: string;
  target_host_id: string;
  packages: boolean;
  reboot: boolean;
  source_action: 'leave' | 'shutdown';
  acknowledge_unsigned: boolean;
  acknowledge_overwrite: boolean;
  /** The host restored onto keeps its own network settings, not the snapshot's. */
  keep_network: boolean;
}

/** Started (``recovery_id``), or held for a second approver. */
export interface RecoveryAnswer {
  id?: string;
  recovery_id?: string;
  status: string;
  request_id?: string;
}

export interface Machine {
  mac: string;
  hostname?: string | null;
  cpus?: number | null;
  memory_mib?: number | null;
  disk_bytes?: number | null;
  product?: string | null;
  serial?: string | null;
}

export interface RebuildOptions {
  available: boolean;
  refusal?: string | null;
  refusal_text?: string | null;
  alive?: boolean;
  snapshots?: string[];
  install_sources?: { id: string; name: string; version: string }[];
  wipe_sources?: { id: string; name: string }[];
  machines?: Machine[];
  own_mac?: string | null;
  wired_mac?: string | null;
  source?: HostSheet;
}

export interface RebuildRequest {
  snapshot: string;
  install_source_id: string;
  mac: string;
  identity: 'keep' | 'new';
  name?: string | null;
  source_action: 'leave' | 'shutdown' | 'wipe';
  wipe_source_id?: string | null;
  /** The machine keeps the network its installer gave it, not the snapshot's. */
  keep_network: boolean;
}

export interface DrillCheck {
  kind: string;
  passed: boolean;
  unit?: string;
  port?: number;
  path?: string;
  detail?: string | null;
}

export interface Recovery {
  id: string;
  kind: 'restore_to' | 'clone' | 'migrate' | 'rebuild' | 'drill';
  state: string;
  source_host_id: string;
  source: string | null;
  target: string | null;
  new_host: string | null;
  snapshot: string | null;
  name: string | null;
  source_action: string;
  source_state: string | null;
  message: string | null;
  result: { passed: boolean; checks: DrillCheck[] } | null;
  mac: string | null;
  keep_network?: boolean | null;
  requested_by: string;
  approved_by: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface DrillProbe {
  kind: 'service' | 'port' | 'file';
  unit?: string;
  port?: number;
  path?: string;
  sha256?: string;
}

export interface DrillPolicy {
  enabled: boolean;
  interval_days: number;
  hypervisor_host_id: string | null;
  network: string | null;
  probes: DrillProbe[];
  last_started_at?: string | null;
  /** On the hypervisor's isolated drill network (no network named). */
  isolated?: boolean;
}

export interface DrillInfo {
  drill: DrillPolicy | null;
  hypervisors: { id: string; fqdn: string }[];
  drills: Recovery[];
}

export const getRestoreToOptions = async (hostId: string): Promise<RestoreToOptions> =>
  (await axiosInstance.get<RestoreToOptions>(`${base}/host/${hostId}/backups/restore-to`)).data;

export const restoreToHost = async (hostId: string, body: RestoreToRequest): Promise<RecoveryAnswer> =>
  (await axiosInstance.post<RecoveryAnswer>(`${base}/host/${hostId}/backups/restore-to`, body)).data;

export const getRebuildOptions = async (hostId: string): Promise<RebuildOptions> =>
  (await axiosInstance.get<RebuildOptions>(`${base}/host/${hostId}/backups/rebuild`)).data;

export const rebuildHost = async (hostId: string, body: RebuildRequest): Promise<RecoveryAnswer> =>
  (await axiosInstance.post<RecoveryAnswer>(`${base}/host/${hostId}/backups/rebuild`, body)).data;

export const listRecoveries = async (hostId?: string): Promise<Recovery[]> =>
  (await axiosInstance.get<{ recoveries: Recovery[] }>(`${base}/backups/recoveries`,
    { params: hostId ? { host_id: hostId } : {} })).data.recoveries;

export const cancelRecovery = async (id: string): Promise<Recovery> =>
  (await axiosInstance.post<Recovery>(`${base}/backups/recoveries/${id}/cancel`)).data;

export const getDrill = async (hostId: string): Promise<DrillInfo> =>
  (await axiosInstance.get<DrillInfo>(`${base}/host/${hostId}/backups/drill`)).data;

export const putDrill = async (hostId: string, body: DrillPolicy): Promise<DrillPolicy> =>
  (await axiosInstance.put<{ drill: DrillPolicy }>(`${base}/host/${hostId}/backups/drill`, body)).data.drill;

export const runDrill = async (hostId: string): Promise<Recovery> =>
  (await axiosInstance.post<Recovery>(`${base}/host/${hostId}/backups/drill/run`)).data;
