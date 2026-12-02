// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Backups (Phase 24, Community): the target, every host's backup standing
// with Back up now and Restore files, and the recent jobs.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Alert, Box, Chip, CircularProgress, Paper, Snackbar, Stack, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import { BACKUP_STATUS_ORDER, getBackupOverview } from '../Services/backups';
import type { BackupOverview, BackupStatus } from '../Services/backups';
import { hasPermission, SecurityRoles } from '../Services/permissions';
import BackupTargets, { storageHostIds } from '../Components/Backups/BackupTargets';
import BackupHostsTable from '../Components/Backups/BackupHostsTable';
import BackupClearJobs from '../Components/Backups/BackupClearJobs';
import BackupRunsList from '../Components/Backups/BackupRunsList';
import BackupTagPolicies from '../Components/Backups/BackupTagPolicies';
import BackupEscrowBanner from '../Components/Backups/BackupEscrowBanner';
import BackupKeyExportCard from '../Components/Backups/BackupKeyExportCard';
import BackupServerCard from '../Components/Backups/BackupServerCard';
import CloudBackupSection from '../Components/CloudBackup/CloudBackupSection';
import { statusColor, statusLabel } from '../Components/Backups/backupLabels';
import { useVisiblePolling } from '../hooks/useVisiblePolling';
import BackupReadinessCard from '../Components/Backups/BackupReadinessCard';
import BackupApprovalsCard from '../Components/Backups/BackupApprovalsCard';
import BackupFleetRestoresCard from '../Components/Backups/BackupFleetRestores';
import BackupRecoveriesCard from '../Components/Backups/BackupRecoveriesCard';
import BackupLegalHoldsCard from '../Components/Backups/BackupLegalHolds';
import BackupCloudCopy from '../Components/Backups/BackupCloudCopy';

const Backups: React.FC = () => {
    const { t } = useTranslation();
    const [data, setData] = useState<BackupOverview | null>(null);
    const [error, setError] = useState(false);
    const [message, setMessage] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);
    const [canManage, setCanManage] = useState(false);
    const [canRestore, setCanRestore] = useState(false);
    const [refreshKey, setRefreshKey] = useState(0);
    // A status chip filters the hosts table; clicking it again shows all.
    const [shown, setShown] = useState<BackupStatus | null>(null);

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
            .catch(() => undefined);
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
            <Box display="flex" justifyContent="center" sx={{ mt: 4 }}><CircularProgress /></Box>
        );
    }

    return (
        <Box>
            <Typography variant="h5" sx={{ mb: 2 }}>{t('backups.title', 'Backups')}</Typography>
            <BackupServerCard server={data.server} hosts={data.hosts} canManage={canManage} onChanged={changed} />
            <BackupEscrowBanner refreshKey={refreshKey} />
            {canManage && <BackupKeyExportCard refreshKey={refreshKey} />}
            <BackupTargets data={data} canManage={canManage} onChanged={changed} />
            <BackupReadinessCard canManage={canManage} refreshKey={refreshKey} />
            <BackupApprovalsCard canManage={canManage} canRestore={canRestore} onChanged={changed} />
            <BackupFleetRestoresCard canRestore={canRestore} hosts={data.hosts} refreshKey={refreshKey} />
            <BackupRecoveriesCard canRestore={canRestore} refreshKey={refreshKey} />
            <BackupLegalHoldsCard canManage={canManage} refreshKey={refreshKey} />
            <BackupCloudCopy canManage={canManage} canRestore={canRestore} refreshKey={refreshKey} />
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
                        storageHostId={storageHostIds(data)} canManage={canManage}
                        canRestore={canRestore} onChanged={changed} onError={setMessage} onNotice={setNotice} />
                )}
            </Paper>
            <BackupTagPolicies canManage={canManage} onChanged={changed} onNotice={setNotice} onError={setMessage} />
            <CloudBackupSection onError={setMessage} />
            <Paper variant="outlined" sx={{ p: 2, overflowX: 'auto' }}>
                <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ mb: 1 }}>
                    <Typography variant="h6">{t('backups.runs.title', 'Recent jobs')}</Typography>
                    {canManage && <BackupClearJobs onCleared={changed} />}
                </Stack>
                <BackupRunsList hostNames={hostNames} refreshKey={refreshKey} />
            </Paper>
            <Snackbar open={message !== null} autoHideDuration={6000} onClose={() => setMessage(null)}>
                <Alert severity="error" onClose={() => setMessage(null)}>{message}</Alert>
            </Snackbar>
            <Snackbar open={notice !== null && message === null} autoHideDuration={6000} onClose={() => setNotice(null)}>
                <Alert severity="info" onClose={() => setNotice(null)}>{notice}</Alert>
            </Snackbar>
        </Box>
    );
};

export default Backups;
