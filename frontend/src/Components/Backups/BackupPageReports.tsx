// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// What needs a look that the Backups page knows itself, from the overview it
// already loads: hosts whose backups failed, are overdue or never ran (the
// Hosts tab), and each target's warnings and quota and the SysManage
// server's own backup (the Storage tab).  Reported like a card's items, so
// the Overview and the tab counts see them.

import React from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import type { BackupOverview, BackupStatus } from '../../Services/backups';
import { formatCount, statusLabel } from './backupLabels';
import { serverMessage } from './BackupServerCard';
import { warningSeverity, warningText } from './BackupStorageStatus';
import { quotaStateLabel } from './BackupTargetQuota';
import { targetsOf } from './BackupTargets';
import { TabScope, useReportAttention } from './backupAttention';
import type { AttentionEntry } from './backupAttention';
import { tabLabel } from './BackupOverviewTab';

// Host states that need someone, and how badly.
const HOST_ATTENTION: [BackupStatus, AttentionEntry['severity']][] = [
    ['failed', 'error'],
    ['overdue', 'warning'],
    ['never', 'warning'],
    ['incomplete', 'warning'],
    ['not_equipped', 'info'],
];

export const hostItems = (t: TFunction, data: BackupOverview): AttentionEntry[] =>
    HOST_ATTENTION.filter(([status]) => (data.counts[status] ?? 0) > 0)
        .map(([status, severity]) => ({
            key: status, severity, count: data.counts[status],
            text: `${statusLabel(t, status)}: ${formatCount(data.counts[status])}`,
        }));

const QUOTA_SEVERITY: Record<string, AttentionEntry['severity']> = { near: 'warning', over: 'warning', blocked: 'error' };

export const storageReports = (t: TFunction, data: BackupOverview) =>
    targetsOf(data).map(target => ({
        id: `target-${target.id}`,
        title: target.name || t('backups.tabs.storage', 'Storage'),
        items: [
            ...target.warnings.map(w => ({
                key: w, severity: warningSeverity(w, target), text: warningText(t, target, data.hosts, w),
            })),
            ...(target.quota?.state && QUOTA_SEVERITY[target.quota.state] ? [{
                key: 'quota', severity: QUOTA_SEVERITY[target.quota.state], text: quotaStateLabel(t, target.quota),
            }] : []),
        ],
    }));

const Report: React.FC<{ id: string; title: React.ReactNode; items: AttentionEntry[] }> = ({ id, title, items }) => {
    useReportAttention(id, title, items);
    return null;
};

const BackupPageReports: React.FC<{ data: BackupOverview }> = ({ data }) => {
    const { t } = useTranslation();
    const server = data.server?.warn ? [{ key: data.server.status, severity: 'warning' as const,
                                          text: serverMessage(t, data.server) }] : [];
    return (
        <>
            <TabScope tab="hosts">
                <Report id="page-hosts" title={tabLabel(t, 'hosts')} items={hostItems(t, data)} />
            </TabScope>
            <TabScope tab="storage">
                <Report id="page-server" title={t('backups.overview.server', 'This SysManage server')} items={server} />
                {storageReports(t, data).map(r => <Report key={r.id} id={r.id} title={r.title} items={r.items} />)}
            </TabScope>
        </>
    );
};

export default BackupPageReports;
