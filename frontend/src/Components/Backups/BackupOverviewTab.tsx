// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The Backups page's Overview tab: only what needs a look, from every other
// tab, each group with a button to its tab.  When nothing does, it says so,
// but only once every card has loaded (or failed to): until then it says it
// is still checking, never that all is clear (Bryan, 2026-12-05).

import React from 'react';
import { Alert, Box, Button, CircularProgress, Paper, Stack, Typography } from '@mui/material';
import type { AlertColor } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { anyPending, BACKUP_TABS, readyReports } from './backupAttention';
import type { AttentionReport, BackupTab } from './backupAttention';

export const tabLabel = (t: TFunction, tab: BackupTab): string => {
    switch (tab) {
        case 'overview': return t('backups.tabs.overview', 'Overview');
        case 'hosts': return t('backups.tabs.hosts', 'Hosts');
        case 'storage': return t('backups.tabs.storage', 'Storage');
        case 'restores': return t('backups.tabs.restores', 'Restores');
        case 'cloud': return t('backups.tabs.cloud', 'Cloud data');
        default: return t('backups.tabs.jobs', 'Jobs');
    }
};

const RANK: Record<AlertColor, number> = { error: 3, warning: 2, info: 1, success: 0 };

/** The worst severity reported on ``tab`` (its label's badge color). */
export const worstOnTab = (reports: Record<string, AttentionReport>, tab: BackupTab): AlertColor | null => {
    let worst: AlertColor | null = null;
    for (const [, report] of readyReports(reports)) {
        if (tab !== 'overview' && report.tab !== tab) continue;
        for (const item of report.items) {
            if (worst === null || RANK[item.severity] > RANK[worst]) worst = item.severity;
        }
    }
    return worst;
};

const worstRank = (report: AttentionReport): number =>
    report.items.reduce((worst, item) => Math.max(worst, RANK[item.severity]), 0);

/** Neutral, not green: some cards have not answered yet. */
const Checking: React.FC<{ text: string; testId: string }> = ({ text, testId }) => (
    <Stack direction="row" spacing={1} data-testid={testId} role="status" sx={{ alignItems: 'center' }}>
        <CircularProgress size={16} />
        <Typography variant="body2" sx={{ color: 'text.secondary' }}>{text}</Typography>
    </Stack>
);

const BackupOverviewTab: React.FC<{
    reports: Record<string, AttentionReport>;
    onOpen: (tab: BackupTab) => void;
}> = ({ reports, onOpen }) => {
    const { t } = useTranslation();
    const ready = readyReports(reports);
    const pending = anyPending(reports);
    const groups = BACKUP_TABS.filter(tab => tab !== 'overview')
        .map(tab => ({
            tab,
            entries: ready.filter(([, r]) => r.tab === tab)
                .sort(([, a], [, b]) => (worstRank(b) - worstRank(a))),
        }))
        .filter(group => group.entries.length > 0);
    if (groups.length === 0 && pending) {
        return (
            <Checking testId="backups-checking"
                text={t('backups.overview.checking', 'Checking every section for anything that needs attention...')} />
        );
    }
    if (groups.length === 0) {
        return (
            <Alert severity="success" data-testid="backups-all-clear">
                {t('backups.overview.allClear',
                    'Nothing needs attention: every host is backing up, the storage is healthy and nothing is waiting on you.')}
            </Alert>
        );
    }
    return (
        <Stack spacing={2} data-testid="backups-overview">
            {groups.map(({ tab, entries }) => (
                <Paper key={tab} variant="outlined" sx={{ p: 2 }} data-testid={`backups-overview-${tab}`}>
                    <Stack direction="row" sx={{ justifyContent: 'space-between', alignItems: 'center', mb: 1 }}>
                        <Typography variant="h6">{tabLabel(t, tab)}</Typography>
                        <Button size="small" variant="outlined" onClick={() => onOpen(tab)}>
                            {t('backups.overview.open', 'Open {{tab}}', { tab: tabLabel(t, tab) })}
                        </Button>
                    </Stack>
                    <Stack spacing={1}>
                        {entries.flatMap(([id, report]) => report.items.map(item => (
                            <Alert key={`${id}:${item.key}`} severity={item.severity}>
                                <Box component="span" sx={{ fontWeight: 600 }}>{report.title}</Box>
                                {': '}{item.text}
                            </Alert>
                        )))}
                    </Stack>
                </Paper>
            ))}
            {pending && (
                <Checking testId="backups-checking-more"
                    text={t('backups.overview.checkingMore', 'Other sections are still loading.')} />
            )}
        </Stack>
    );
};

export default BackupOverviewTab;
