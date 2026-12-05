// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The Backups page's Recent jobs card: the newest job in one line, the jobs
// that failed and have not since succeeded always in view, and the whole
// list (BackupRunsList) folded behind Show details.  It reads the newest
// page itself, since the folded list is not mounted.

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { getRuns } from '../../Services/backups';
import type { BackupRun } from '../../Services/backups';
import { useVisiblePolling } from '../../hooks/useVisiblePolling';
import AttentionCard from './AttentionCard';
import { useFirstLoad } from './backupAttention';
import type { AttentionItem } from './AttentionCard';
import BackupClearJobs from './BackupClearJobs';
import BackupRunsList from './BackupRunsList';
import { actionLabel, formatTime, runStatusColor, runStatusLabel } from './backupLabels';

const NEWEST = 25;
// A failure stays in view this long unless the same job on the same host
// has succeeded since.
const SHOWN_MS = 24 * 3600 * 1000;

/** Failed jobs of the last day with no later success of the same job on the
 * same host (``runs`` newest first). */
export const failedJobs = (runs: BackupRun[], now: number = Date.now()): BackupRun[] => {
    const settled = new Set<string>();
    const failed: BackupRun[] = [];
    for (const run of runs) {
        const key = `${run.host_id}/${run.action}`;
        if (run.status === 'ok') {
            settled.add(key);
            continue;
        }
        const when = Date.parse(run.finished_at ?? run.queued_at ?? '');
        const recent = Number.isNaN(when) || now - when < SHOWN_MS;
        if (runStatusColor(run.status) === 'error' && recent && !settled.has(key)) {
            failed.push(run);
            settled.add(key);
        }
    }
    return failed;
};

const jobText = (t: TFunction, run: BackupRun, hostNames: Record<string, string>): string =>
    t('backups.runs.jobLine', '{{action}} on {{host}}: {{status}}, {{when}}', {
        action: actionLabel(t, run.action), host: hostNames[run.host_id] ?? run.host_id,
        status: runStatusLabel(t, run), when: formatTime(run.finished_at ?? run.queued_at),
    });

const BackupRecentJobs: React.FC<{
    hostNames: Record<string, string>;
    refreshKey?: number;
    canManage: boolean;
    onCleared: () => void;
    /** Whether the Jobs tab is open: the paged list loads (and polls) only then. */
    shown?: boolean;
}> = ({ hostNames, refreshKey = 0, canManage, onCleared, shown = true }) => {
    const { t } = useTranslation();
    const [runs, setRuns] = useState<BackupRun[] | null>(null);
    const [total, setTotal] = useState(0);
    const loaded = useFirstLoad('recent-jobs', true);

    const load = useCallback(async () => {
        try {
            const data = await getRuns({ limit: NEWEST, offset: 0 });
            setRuns(data.runs);
            setTotal(data.total);
        } catch {
            setRuns(null);
        } finally {
            loaded();
        }
    }, [loaded]);
    useEffect(() => { void load(); }, [load, refreshKey]);
    useVisiblePolling(load, 15000, true);

    const failed = runs ? failedJobs(runs) : [];
    const items: AttentionItem[] = failed.map(run => ({
        key: run.id,
        severity: 'error',
        text: jobText(t, run, hostNames) + (run.message ? ` - ${run.message}` : ''),
    }));
    let summary: string;
    if (runs && runs.length > 0) {
        summary = t('backups.runs.summary', '{{count}} jobs. Newest: {{job}}', {
            count: total, job: jobText(t, runs[0], hostNames) });
    } else {
        summary = t('backups.runs.empty', 'No backup jobs yet.');
    }
    return (
        <AttentionCard id="recent-jobs" title={t('backups.runs.title', 'Recent jobs')}
            actions={canManage ? <BackupClearJobs onCleared={onCleared} /> : undefined}
            summary={summary} items={items} alwaysOpen>
            {shown && runs && runs.length > 0 && <BackupRunsList hostNames={hostNames} refreshKey={refreshKey} />}
        </AttentionCard>
    );
};

export default BackupRecentJobs;
