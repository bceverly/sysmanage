// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The hosts grid's bulk actions, ONE request for all the checked hosts
// (ROADMAP 28.5, 2026-12-17).  One request per host meant the server never
// saw a fleet-wide command, so four-eyes could not hold it.  The answer is
// either what was sent and why each other host was not, or, above the
// tenant's threshold, "awaiting_approval" (see fleetFourEyes.ts).

import api from './api';
import type { FleetHeld } from './fleetFourEyes';

export interface BulkHostsSkipped {
  host_id: string;
  fqdn: string | null;
  reason: string;
}

export interface BulkHostsResult {
  requested: number;
  sent: number;
  skipped: BulkHostsSkipped[];
}

export type BulkHostsAnswer = BulkHostsResult | FleetHeld;

export type BulkHostsAction =
  | 'reboot' | 'shutdown' | 'update-agent' | 'deploy-opentelemetry'
  // 2026-12-18: delete is held like the others; refresh never is, and
  // approve never is either since 2026-12-21 (as approving one host).
  | 'approve' | 'delete' | 'refresh';

export const doBulkHostAction = async (
  action: BulkHostsAction,
  hostIds: readonly (string | number)[],
): Promise<BulkHostsAnswer> => {
  const response = await api.post<BulkHostsAnswer>(`/api/v1/hosts/${action}`, {
    host_ids: hostIds.map(String),
  });
  return response.data;
};
