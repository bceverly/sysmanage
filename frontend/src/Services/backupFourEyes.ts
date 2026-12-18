// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes restore approval (ROADMAP 27.2, Enterprise backup_ops_engine):
// with the setting on, a restore over a host's own files waits for a second
// person with the restore role.  The server answers 402 without the engine.

import axiosInstance from './api';

const base = '/api/v1';

export interface RestoreRequest {
  id: string;
  /** restore / rebuild / clone / wipe / migrate (2026-11-24); every request
   *  so far is a restore.  The card labels the others when they land. */
  kind?: string;
  /** where a rebuild or clone goes; null for a restore */
  target?: Record<string, unknown> | null;
  host_id: string | null;
  fqdn: string | null;
  /** a fleet restore's request: its job's name and how many hosts */
  name?: string | null;
  hosts?: number | null;
  /** pending / approved / rejected / withdrawn / expired */
  status: string;
  snapshot: string;
  include: string[];
  packages: boolean;
  requested_by: string;
  requested_at: string | null;
  decided_by: string | null;
  decided_at: string | null;
  reason: string | null;
  run_id: string | null;
  /** a fleet-wide command (no one host: host_id and fqdn are null) */
  fleet?: boolean;
  /** does the person looking hold the role approving it needs */
  can_approve?: boolean;
}

/** Four-eyes for fleet-wide commands: on or off, and how many hosts at once
 *  go ahead without a second approver. */
export interface FleetFourEyes {
  enabled: boolean;
  hosts: number;
  /** The rate-based hold's window in minutes (28.5, 2026-12-18). */
  window?: number;
  can_edit: boolean;
}

export interface FourEyes {
  enabled: boolean;
  ttl_hours: number;
  fleet?: FleetFourEyes;
  requests: RestoreRequest[];
}

export const getFourEyes = async (): Promise<FourEyes> =>
  (await axiosInstance.get<FourEyes>(`${base}/backups/four-eyes`)).data;

export const setFourEyes = async (enabled: boolean) =>
  (await axiosInstance.put(`${base}/backups/four-eyes`, { enabled })).data;

export const setFleetFourEyes = async (enabled: boolean, hosts: number, window?: number) =>
  (await axiosInstance.put(`${base}/backups/four-eyes/fleet`, { enabled, hosts, window })).data;

export const approveRestore = async (id: string) =>
  (await axiosInstance.post(`${base}/backups/restore-requests/${id}/approve`)).data;

export const rejectRestore = async (id: string, reason: string | null) =>
  (await axiosInstance.post(`${base}/backups/restore-requests/${id}/reject`, { reason })).data;

export const withdrawRestore = async (id: string) =>
  (await axiosInstance.post(`${base}/backups/restore-requests/${id}/withdraw`)).data;
