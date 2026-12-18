// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes for fleet-wide commands (Enterprise backup_ops_engine): with the
// tenant's setting on, a command aimed at more hosts at once than its
// threshold answers "awaiting_approval" instead of running, and waits on the
// Backups page's approvals card for a second person with the action's role.

import i18n from 'i18next';
import type { TFunction } from 'i18next';

export interface FleetHeld {
  status: 'awaiting_approval';
  request_id: string;
  kind: string;
  /** null: every host at a federation site that has not reported its count. */
  hosts: number | null;
  /** A held per-host request (kind host_command) aimed at its hosts all at
   *  once, rather than the last of many sent one at a time. */
  whole?: boolean;
}

export const isHeld = (answer: unknown): answer is FleetHeld =>
  !!answer && typeof answer === 'object'
  && (answer as { status?: unknown }).status === 'awaiting_approval';

/** What the page that started a held command tells the person who asked. */
export const heldText = (t: TFunction, answer: FleetHeld): string =>
  answer.hosts === null
    ? t('fleetFourEyes.heldUnknown',
      'This is aimed at every host at a site that has not yet reported how many hosts it has, so it waits for a second person with the same role to approve it on the Backups page.')
    : t('fleetFourEyes.held',
    'This is aimed at {{count}} hosts, so it waits for a second person with the same role to approve it on the Backups page.',
    { count: answer.hosts ?? 0 });

/** The rate-based hold (28.5): commands sent to many hosts one at a time
 *  within the tenant's window; this one waits for a second approver. */
export const rateHeldText = (t: TFunction, answer: FleetHeld): string =>
  t('fleetFourEyes.rateHeld',
    'You have sent commands to {{count}} hosts one at a time within a few minutes, so this one waits for a second person with the same role to approve it on the Backups page.',
    { count: answer.hosts ?? 0 });

/** Told from the API client for any per-host action the server held. */
export const announceRateHeld = (answer: FleetHeld): void => {
  const t = i18n.t.bind(i18n) as TFunction;
  alert(answer.whole ? heldText(t, answer) : rateHeldText(t, answer));
};

/** A saved schedule whose runs wait until a second person approves it
 *  (28.5): job templates and upgrade profiles on more hosts than the
 *  threshold. */
export const scheduleHeldText = (t: TFunction, answer: FleetHeld): string =>
  t('fleetFourEyes.scheduleHeld',
    'Saved. This schedule runs on {{count}} hosts, so its runs wait until a second person with the same role approves it on the Backups page.',
    { count: answer.hosts ?? 0 });

export const announceScheduleHeld = (answer: FleetHeld): void => {
  alert(scheduleHeldText(i18n.t.bind(i18n) as TFunction, answer));
};
