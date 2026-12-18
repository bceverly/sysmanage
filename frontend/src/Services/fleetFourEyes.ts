// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes for fleet-wide commands (Enterprise backup_ops_engine): with the
// tenant's setting on, a command aimed at more hosts at once than its
// threshold answers "awaiting_approval" instead of running, and waits on the
// Backups page's approvals card for a second person with the action's role.

import type { TFunction } from 'i18next';

export interface FleetHeld {
  status: 'awaiting_approval';
  request_id: string;
  kind: string;
  hosts: number;
}

export const isHeld = (answer: unknown): answer is FleetHeld =>
  !!answer && typeof answer === 'object'
  && (answer as { status?: unknown }).status === 'awaiting_approval';

/** What the page that started a held command tells the person who asked. */
export const heldText = (t: TFunction, answer: FleetHeld): string =>
  t('fleetFourEyes.held',
    'This is aimed at {{count}} hosts, so it waits for a second person with the same role to approve it on the Backups page.',
    { count: answer.hosts });
