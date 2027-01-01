// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Backups (Phase 24, Community): the target, every host's backup standing
// with Back up now and Restore files, and the recent jobs.
//
// Six tabs since 2026-12-03 (the page had grown to fourteen stacked
// sections): Overview (only what needs a look), Hosts, Storage, Restores,
// Cloud data, Jobs.  The tab is in the URL (?tab=storage) for links and the
// docs screenshots.  Every tab stays mounted, hidden when not shown, so each
// card loads once and its report reaches the Overview and the tab counts.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Badge, Box, Chip, CircularProgress, Paper, Snackbar, Stack, Tab, Tabs, Typography } from '@mui/material';
import { useSearchParams } from 'react-router';
import { useTranslation } from 'react-i18next';
import { BACKUP_STATUS_ORDER, getBackupOverview } from '../Services/backups';
import type { BackupOverview, BackupStatus } from '../Services/backups';
import { hasPermission, SecurityRoles } from '../Services/permissions';
import BackupTargets, { storageHostIds, storageJobsByHost } from '../Components/Backups/BackupTargets';
import BackupHostsTable from '../Components/Backups/BackupHostsTable';
import BackupRecentJobs from '../Components/Backups/BackupRecentJobs';
import BackupTagPolicies from '../Components/Backups/BackupTagPolicies';
import BackupEscrowBanner from '../Components/Backups/BackupEscrowBanner';
import BackupKeyExportCard from '../Components/Backups/BackupKeyExportCard';
import BackupTenantKeyCard from '../Components/Backups/BackupTenantKeyCard';
import BackupServerCard from '../Components/Backups/BackupServerCard';
import OpenBAOEscrowAlert from '../Components/OpenBAOEscrowAlert';
import CloudBackupSection from '../Components/CloudBackup/CloudBackupSection';
import { statusColor, statusLabel } from '../Components/Backups/backupLabels';
import { useVisiblePolling } from '../hooks/useVisiblePolling';
import BackupReadinessCard from '../Components/Backups/BackupReadinessCard';
import BackupApprovalsCard from '../Components/Backups/BackupApprovalsCard';
import BackupFleetRestoresCard from '../Components/Backups/BackupFleetRestores';
import BackupRecoveriesCard from '../Components/Backups/BackupRecoveriesCard';
import BackupLegalHoldsCard from '../Components/Backups/BackupLegalHolds';
import BackupCloudCopy from '../Components/Backups/BackupCloudCopy';
import BackupGoneHosts from '../Components/Backups/BackupGoneHosts';
import BackupOverviewTab, { tabLabel, worstOnTab } from '../Components/Backups/BackupOverviewTab';
import BackupPageReports from '../Components/Backups/BackupPageReports';
import MacFullDiskAccessCard from '../Components/MacFullDiskAccess/MacFullDiskAccessCard';
import { familyOf } from '../utils/osFamily';
import {
    anyPending, AttentionLoading, AttentionProvider, BACKUP_TABS, isBackupTab, TabScope, useAttentionStore, useTabCounts,
} from '../Components/Backups/backupAttention';
import type { BackupTab } from '../Components/Backups/backupAttention';

const TabPanel: React.FC<{ tab: BackupTab; shown: BackupTab; children: React.ReactNode }> = ({ tab, shown, children }) => (
    <Box role="tabpanel" id={`backups-tabpanel-${tab}`} aria-labelledby={`backups-tab-${tab}`}
        hidden={tab !== shown} data-testid={`backups-panel-${tab}`}>
        <TabScope tab={tab}>{children}</TabScope>
    </Box>
);

/** The longest the page waits for its cards before showing anyway. */
const SETTLE_LIMIT_MS = 20000;

const Backups: React.FC = () => {
    const { t } = useTranslation();
    const [data, setData] = useState<BackupOverview | null>(null);
    const [error, setError] = useState(false);
    const [message, setMessage] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    const [canManage, setCanManage] = useState(false);
    const [canRestore, setCanRestore] = useState(false);
    // Which cards show depends on the roles: until they are known, the
    // Overview cannot say all is clear.
    const [rolesKnown, setRolesKnown] = useState(false);
    const [refreshKey, setRefreshKey] = useState(0);
    // A status chip filters the hosts table; clicking it again shows all.
    const [shown, setShown] = useState<BackupStatus | null>(null);
    const [params, setParams] = useSearchParams();
    const requested = params.get('tab');
    const tab: BackupTab = isBackupTab(requested) ? requested : 'overview';
    const openTab = useCallback((next: BackupTab) => {
        setParams(current => {
            const out = new URLSearchParams(current);
            if (next === 'overview') out.delete('tab');
            else out.set('tab', next);
            return out;
        }, { replace: true });
    }, [setParams]);
    const [reports, report] = useAttentionStore();
    const counts = useTabCounts(reports);
    // Show the page once, complete (Bryan, 2026-12-12: the Overview badge
    // read 1, then 3 as the cards came in).  The cards mount and load hidden;
    // the page appears when every card's first load has settled.  Their
    // loading markers arrive in effects after the first render, so nothing
    // is trusted before this page has mounted.  A card that never settles
    // cannot hold the page back for more than SETTLE_LIMIT_MS.
    const [mounted, setMounted] = useState(false);
    const [gaveUp, setGaveUp] = useState(false);
    useEffect(() => {
        setMounted(true);
        const timer = setTimeout(() => setGaveUp(true), SETTLE_LIMIT_MS);
        return () => clearTimeout(timer);
    }, []);
    const settled = gaveUp || (mounted && rolesKnown && !anyPending(reports));
    useEffect(() => {
        if (gaveUp && anyPending(reports)) {
            const waiting = Object.keys(reports).filter(id => reports[id].pending);
            console.warn('Backups page shown before these cards finished loading:', waiting);
        }
    }, [gaveUp]); // eslint-disable-line react-hooks/exhaustive-deps

    const load = useCallback(async () => {
        try {
            setData(await getBackupOverview());
            setError(false);
        } catch {
            setError(true);
        }
    }, []);

    useEffect(() => {
        void load();
        Promise.all([hasPermission(SecurityRoles.MANAGE_BACKUPS), hasPermission(SecurityRoles.RESTORE_FILES)])
            .then(([manage, restore]) => {
                setCanManage(manage);
                setCanRestore(restore);
            })
            .catch(() => undefined)
            .finally(() => setRolesKnown(true));
    }, [load]);
    useVisiblePolling(load, 15000, true);

    const changed = useCallback(() => {
        void load();
        setRefreshKey(k => k + 1);
    }, [load]);
    const hostNames = useMemo(
        () => Object.fromEntries((data?.hosts ?? []).map(h => [h.host_id, h.fqdn])),
        [data],
    );

    if (!data) {
        return error ? (
            <Alert severity="error">{t('backups.loadError', 'Could not load the backups.')}</Alert>
        ) : (
            <Box sx={{ display: 'flex', justifyContent: 'center', mt: 4 }}><CircularProgress /></Box>
        );
    }

    return (
        <AttentionProvider report={report}>
            {!settled && (
                <Box data-testid="backups-settling" sx={{ display: 'flex', justifyContent: 'center', mt: 4 }}>
                    <CircularProgress />
                </Box>
            )}
            <Box sx={settled ? undefined : { display: 'none' }}>
                <Typography variant="h5" sx={{ mb: 2 }}>{t('backups.title', 'Backups')}</Typography>
                <AttentionLoading id="page-roles" loading={!rolesKnown} />
                <BackupEscrowBanner refreshKey={refreshKey} />
                <BackupPageReports data={data} />
                <Tabs value={tab} onChange={(_e, next: BackupTab) => openTab(next)} sx={{ mb: 2 }}
                    variant="scrollable" allowScrollButtonsMobile aria-label={t('backups.title', 'Backups')}>
                    {BACKUP_TABS.map(name => {
                        const worst = worstOnTab(reports, name);
                        const color = worst === 'error' || worst === 'warning' ? worst : 'info';
                        return (
                            <Tab key={name} value={name} id={`backups-tab-${name}`} aria-controls={`backups-tabpanel-${name}`}
                                data-testid={`backups-tab-${name}`}
                                label={counts[name] > 0 ? (
                                    <Badge badgeContent={counts[name]} color={color} sx={{ pr: 1.5 }}
                                        data-testid={`backups-tab-${name}-count`}>
                                        {tabLabel(t, name)}
                                    </Badge>
                                ) : tabLabel(t, name)} />
                        );
                    })}
                </Tabs>
                <TabPanel tab="overview" shown={tab}>
                    <BackupOverviewTab reports={reports} onOpen={openTab} />
                </TabPanel>
                <TabPanel tab="hosts" shown={tab}>
                    <Stack direction="row" spacing={1} sx={{ mb: 2, flexWrap: 'wrap', rowGap: 1 }}>
                        {BACKUP_STATUS_ORDER.filter(s => data.counts[s]).map(s => (
                            <Chip key={s} variant={shown === s ? 'filled' : 'outlined'} color={statusColor(s)}
                                label={`${statusLabel(t, s)}: ${data.counts[s]}`}
                                onClick={() => setShown(current => (current === s ? null : s))}
                                aria-pressed={shown === s} />
                        ))}
                        {shown && (
                            <Chip variant="outlined" label={t('backups.hosts.showAll', 'Show all hosts')}
                                onClick={() => setShown(null)} />
                        )}
                    </Stack>
                    <Paper variant="outlined" sx={{ p: 2, mb: 3, overflowX: 'auto' }}>
                        {data.hosts.length === 0 ? (
                            <Alert severity="info">{t('backups.empty', 'There are no approved hosts yet.')}</Alert>
                        ) : (
                            <BackupHostsTable rows={shown ? data.hosts.filter(h => h.status === shown) : data.hosts} hasTarget={data.target !== null}
                                storageHostId={storageHostIds(data)} storageJobs={storageJobsByHost(data)} canManage={canManage}
                                canRestore={canRestore} onChanged={changed} onError={setMessage} onNotice={setNotice} />
                        )}
                    </Paper>
                    <BackupTagPolicies canManage={canManage} onChanged={changed} onNotice={setNotice} onError={setMessage} />
                    <MacFullDiskAccessCard show={data.hosts.some(h => familyOf(h) === 'macos')} />
                </TabPanel>
                <TabPanel tab="storage" shown={tab}>
                    <BackupServerCard server={data.server} hosts={data.hosts} canManage={canManage} onChanged={changed} />
                    <OpenBAOEscrowAlert refreshKey={refreshKey} />
                    <BackupTargets data={data} canManage={canManage} onChanged={changed} />
                    <BackupCloudCopy canManage={canManage} canRestore={canRestore} refreshKey={refreshKey} />
                    <BackupGoneHosts canManage={canManage} refreshKey={refreshKey} />
                    {canManage && <BackupKeyExportCard refreshKey={refreshKey} />}
                    <BackupTenantKeyCard canManage={canManage} refreshKey={refreshKey} />
                </TabPanel>
                <TabPanel tab="restores" shown={tab}>
                    <BackupReadinessCard canManage={canManage} refreshKey={refreshKey} />
                    <BackupApprovalsCard canManage={canManage} canRestore={canRestore} onChanged={changed} />
                    <BackupFleetRestoresCard canRestore={canRestore} hosts={data.hosts} refreshKey={refreshKey} />
                    <BackupRecoveriesCard canRestore={canRestore} refreshKey={refreshKey} />
                    <BackupLegalHoldsCard canManage={canManage} refreshKey={refreshKey} />
                </TabPanel>
                <TabPanel tab="cloud" shown={tab}>
                    <CloudBackupSection onError={setMessage} />
                </TabPanel>
                <TabPanel tab="jobs" shown={tab}>
                    <BackupRecentJobs hostNames={hostNames} refreshKey={refreshKey} canManage={canManage} onCleared={changed}
                        shown={tab === 'jobs'} />
                </TabPanel>
                <Snackbar open={message !== null} autoHideDuration={6000} onClose={() => setMessage(null)}>
                    <Alert severity="error" onClose={() => setMessage(null)}>{message}</Alert>
                </Snackbar>
                <Snackbar open={notice !== null && message === null} autoHideDuration={6000} onClose={() => setNotice(null)}>
                    <Alert severity="info" onClose={() => setNotice(null)}>{notice}</Alert>
                </Snackbar>
            </Box>
        </AttentionProvider>
    );
};

export default Backups;
