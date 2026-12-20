// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The words for a reboot the agent holds until a backup job finishes
// (2026-12-20): the host page's notice and the host list's chip.

import type { TFunction } from 'i18next';

import type { RebootDeferral } from '../../Services/hosts';
import { actionLabel } from '../Backups/backupLabels';
import { formatUTCTimestamp } from '../../utils/dateUtils';

/** The job a deferral waits for, named the way the Backups page names it. */
export const jobName = (t: TFunction, deferral: RebootDeferral): string => {
    const action = deferral.job?.action;
    return action ? actionLabel(t, action) : t('rebootDeferred.unknownJob', 'unknown job');
};

/** "Reboot waiting for a backup job to finish: Full-read verification, 47% read, started 16:04." */
export const deferralText = (t: TFunction, deferral: RebootDeferral): string => {
    const job = jobName(t, deferral);
    const started = formatUTCTimestamp(deferral.job?.started_at ?? null);
    const percent = deferral.job?.percent;
    if (deferral.kind === 'release_upgrade') {
        return t('rebootDeferred.releaseUpgrade', 'The release upgrade reboots this host, so it waits for a backup job to finish: {{job}}, started {{started}}.', { job, started });
    }
    if (deferral.kind === 'os_upgrade') {
        return t('rebootDeferred.osUpgrade', 'The update restarts this host, so it waits for a backup job to finish: {{job}}, started {{started}}.', { job, started });
    }
    if (percent != null) {
        return t('rebootDeferred.withPercent', 'Reboot waiting for a backup job to finish: {{job}}, {{percent}}% read, started {{started}}.', { job, percent, started });
    }
    return t('rebootDeferred.plain', 'Reboot waiting for a backup job to finish: {{job}}, started {{started}}.', { job, started });
};
