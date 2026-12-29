// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A host's backup on its Info tab (Phase 24): status, last backup and check,
// snapshots, and the same actions as the Backups page.

import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Chip, Stack, Typography } from '@mui/material';
import BackupIcon from '@mui/icons-material/Backup';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';
import AsyncButton from '../AsyncButton';
import { useVisiblePolling } from '../../hooks/useVisiblePolling';
import { backupNow, getHostBackup } from '../../Services/backups';
import type { BackupRun, HostBackup } from '../../Services/backups';
import { hasPermission, SecurityRoles } from '../../Services/permissions';
import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { PolicySourceLine } from './PolicySource';
import { UseTagPolicyButton } from './UseTagPolicy';
import BackupPolicyDialog from './BackupPolicyDialog';
import BackupServerDialog from './BackupServerDialog';
import BackupChangesDialog from './BackupChangesDialog';
import BackupPrepareButton from './BackupPrepareButton';
import BackupRepackButton from './BackupRepackButton';
import RestoreFilesDialog from './RestoreFilesDialog';
import { FirstFitNote } from './BackupFirstFit';
import {
    apiDetail,
    coverageLabel,
    formatBytes,
    formatTime,
    heldNote,
    reasonLabel,
    runStatusLabel,
    statusColor,
    statusLabel,
    unreachable,
} from './backupLabels';
import EquipForBackup from './EquipForBackup';
import AntivirusExclusionNote from './AntivirusExclusionNote';
import StorageReachNote from './StorageReachNote';
import EncryptedChip from './EncryptedChip';
import { VerificationLine } from './VerificationStatus';
import { RunProgress } from './BackupStatusCell';
import { LegalHoldButton } from './BackupLegalHolds';
import { CloneToVmButton } from './CloneToVmDialog';
import { RebuildButton } from './RebuildDialog';
import { RestoreDrillButton } from './RestoreDrillDialog';
import { RestoreToHostButton } from './RestoreToHostDialog';
import { HostOffsite } from './BackupOffsite';
import { HostMove } from './BackupMove';
import { coverageText } from './CloudCopySchedule';
import { warningSeverity } from './BackupStorageStatus';

// restate's plaintext write cache on this host (encrypted repositories only;
// restate 2.1.0.4 reports its size with each capture), against the target's
// budget.
const WriteCache: React.FC<{ run: BackupRun | null; budgetGb: number }> = ({ run, budgetGb }) => {
    const { t } = useTranslation();
    const cache = (run?.result as { cache?: { bytes?: number } | null } | null)?.cache;
    if (!cache || typeof cache.bytes !== 'number') return null;
    const over = cache.bytes > budgetGb * 1e9;
    return (
        <Typography variant="body2" color={over ? 'warning.main' : undefined}>
            {t('backups.card.writeCache', 'Write cache on this host: {{size}}', { size: formatBytes(cache.bytes) })}
            {over && ` - ${t('backups.card.writeCacheOver', 'over the {{budget}} GB budget', { budget: budgetGb })}`}
        </Typography>
    );
};

const RUNNING_POLL_MS = 5000;

const HostBackupCard: React.FC<{ hostId: string }> = ({ hostId }) => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const proLicensed = useModuleLicensed('backup_engine');
    const [data, setData] = useState<HostBackup | null>(null);
    const [canManage, setCanManage] = useState(false);
    const [canRestore, setCanRestore] = useState(false);
    const [canClone, setCanClone] = useState(false);
    const [editing, setEditing] = useState(false);
    const [restoring, setRestoring] = useState(false);
    const [changes, setChanges] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const load = useCallback(async () => {
        try {
            setData(await getHostBackup(hostId));
        } catch {
            setData(null);
        }
    }, [hostId]);

    useEffect(() => {
        void load();
        Promise.all([hasPermission(SecurityRoles.MANAGE_BACKUPS), hasPermission(SecurityRoles.RESTORE_FILES),
            hasPermission(SecurityRoles.CREATE_CHILD_HOST)])
            .then(([manage, restore, child]) => {
                setCanManage(manage);
                setCanRestore(restore);
                setCanClone(restore && child);
            })
            .catch(() => undefined);
    }, [load]);

    // While a job runs, re-read the card so "Backing up" turns into the
    // result on its own.  Polling stops once nothing is running, and pauses
    // while the tab is hidden.
    useVisiblePolling(load, RUNNING_POLL_MS, !!data?.running);

    if (!data) return null;

    const runNow = async () => {
        setError(null);
        try {
            await backupNow(hostId);
            await load();
        } catch (err) {
            setError(apiDetail(err, t('backups.hosts.backupNowError', 'The backup could not be started.')));
        }
    };

    return (
        <Card>
            <CardContent>
                <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
                    <BackupIcon />
                    <Typography variant="h6" sx={{ flexGrow: 1 }}>{t('backups.card.title', 'Backup')}</Typography>
                    {data.policy?.encryption && <EncryptedChip kind={data.policy.encryption.key_kind} />}
                    <Chip size="small" color={statusColor(data.status)} label={statusLabel(t, data.status)} />
                </Stack>
                {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
                {/* A storage host: what it keeps that is backed up nowhere else (2026-12-20). */}
                {(data.offsite_coverage ?? []).flatMap(entry => entry.codes.map(code => (
                    <Alert key={`${entry.target_id}-${code}`} severity={warningSeverity(code)} sx={{ mb: 1 }}
                           data-testid="host-offsite-coverage">
                        {`${entry.target}: ${coverageText(t, code, entry.detail)}`}
                    </Alert>
                )))}
                {/* Any job going on now, by name: a verification showed only
                    "Running now" deep in the card (2026-12-19). */}
                {data.running && <Box sx={{ mb: 1 }}><RunProgress run={data.running} /></Box>}
                {heldNote(t, data) && (
                    <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>{heldNote(t, data)}</Typography>
                )}
                {!data.equipped && data.reason && (
                    <Alert severity="warning" sx={{ mb: 1 }}>
                        {reasonLabel(t, data.reason)}
                        <EquipForBackup hostId={hostId} equip={data.equip} blocker={data.equip_blocker}
                            canManage={canManage} onChanged={() => void load()} />
                    </Alert>
                )}
                {data.equipped && (
                    <EquipForBackup hostId={hostId} equip={data.equip} blocker={data.equip_blocker}
                        canManage={canManage} onChanged={() => void load()} upgrade />
                )}
                <StorageReachNote hostId={hostId} reach={data.reach} canManage={canManage} onChanged={() => void load()} />
                <AntivirusExclusionNote equip={data.equip} />
                {!data.target && (
                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                        {t('backups.card.noTarget', 'No backup target is set up yet.')}
                    </Typography>
                )}
                <Typography variant="body2">
                    {t('backups.hosts.coverage', 'Coverage')}: {coverageLabel(t, data.coverage)}
                </Typography>
                {data.policy && (
                    <>
                        <PolicySourceLine source={data.policy_source} />
                        <Typography variant="body2">
                            {t('backups.hosts.lastBackup', 'Last backup')}: {formatTime(data.last_good_capture?.finished_at)}
                            {data.last_good_capture && ` (${runStatusLabel(t, data.last_good_capture)})`}
                        </Typography>
                        {data.last_capture && data.last_capture.id !== data.last_good_capture?.id && (
                            <Typography variant="body2">
                                {t('backups.card.lastAttempt', 'Last attempt')}: {formatTime(data.last_capture.finished_at)}
                                {` (${runStatusLabel(t, data.last_capture)})`}
                            </Typography>
                        )}
                        <Typography variant="body2">
                            {t('backups.card.lastCheck', 'Last check')}: {formatTime(data.last_check?.finished_at)}
                            {data.last_check && ` (${runStatusLabel(t, data.last_check)})`}
                        </Typography>
                        <Typography variant="body2">
                            {t('backups.hosts.nextDue', 'Next due')}: {formatTime(data.next_due)}
                        </Typography>
                        <Typography variant="body2">
                            {t('backups.hosts.snapshots', 'Snapshots: {{n}}', { n: data.snapshot_count })}
                            {' - '}{formatBytes(data.policy.repository_bytes)}
                        </Typography>
                        <VerificationLine verification={data.verification} />
                        <HostOffsite offsite={data.offsite} />
                        <HostMove move={data.move} canManage={canManage} onChanged={() => void load()} />
                        <WriteCache run={data.last_good_capture} budgetGb={data.target?.cache_budget_gb ?? 20} />
                        <FirstFitNote fit={data.first_fit} />
                    </>
                )}
                <Stack direction="row" spacing={1} sx={{ mt: 1, flexWrap: 'wrap', rowGap: 1 }}>
                    {canManage && data.target && (
                        <Button size="small" onClick={() => setEditing(true)} disabled={unreachable(data)}>
                            {t('backups.hosts.configure', 'Configure')}
                        </Button>
                    )}
                    {canManage && (
                        <UseTagPolicyButton hostId={hostId} source={data.policy_source} onDone={() => void load()} />
                    )}
                    {canManage && data.policy && (
                        <AsyncButton size="small" variant="outlined" onClick={runNow}
                            disabled={!data.equipped || !data.policy.configured || data.running?.action === 'capture'
                                || unreachable(data)}
                            busyLabel={t('backups.hosts.starting', 'Starting...')}>
                            {t('backups.hosts.backupNow', 'Back up now')}
                        </AsyncButton>
                    )}
                    {canManage && data.policy && data.target?.storage_host_id && (
                        <BackupPrepareButton hostId={hostId}
                            disabled={!!data.running || !(data.policy.storage_ready ?? data.policy.storage_configured)}
                            onStarted={() => void load()} />
                    )}
                    {canManage && data.policy && !data.policy.encryption && data.snapshot_count > 0 && (
                        <BackupRepackButton hostId={hostId} disabled={!!data.running} onStarted={() => void load()} />
                    )}
                    {canManage && data.snapshot_count > 0 && data.policy?.abilities?.includes('status') && (
                        <Button size="small" onClick={() => setChanges(true)}>
                            {t('backups.changes.button', 'What changed')}
                        </Button>
                    )}
                    {canManage && data.snapshot_count > 0 && (
                        <LegalHoldButton hostId={hostId} fqdn={data.fqdn} onPlaced={() => void load()} />
                    )}
                    {canRestore && data.snapshot_count > 0 && (
                        <Button size="small" onClick={() => setRestoring(true)} disabled={unreachable(data)}>
                            {t('backups.hosts.restore', 'Restore files')}
                        </Button>
                    )}
                    {canRestore && data.snapshot_count > 0 && (
                        <RestoreToHostButton hostId={hostId} fqdn={data.fqdn} onStarted={() => void load()} />
                    )}
                    {canClone && data.snapshot_count > 0 && (
                        <CloneToVmButton hostId={hostId} fqdn={data.fqdn} onStarted={() => void load()} />
                    )}
                    {canRestore && data.snapshot_count > 0 && (
                        <RebuildButton hostId={hostId} fqdn={data.fqdn} onStarted={() => void load()} />
                    )}
                    {canManage && canClone && data.snapshot_count > 0 && (
                        <RestoreDrillButton hostId={hostId} fqdn={data.fqdn} />
                    )}
                    <Button size="small" onClick={() => void navigate('/backups')}>
                        {t('backups.card.open', 'All backups')}
                    </Button>
                </Stack>
                {editing && !data.server_host && (
                    <BackupPolicyDialog open hostId={hostId} fqdn={data.fqdn} policy={data.policy}
                        source={data.policy_source} hasBackups={data.snapshot_count > 0}
                        onClose={() => setEditing(false)} onSaved={() => void load()} />
                )}
                {editing && data.server_host && (
                    <BackupServerDialog open hostId={hostId} hosts={[{ host_id: hostId, fqdn: data.fqdn }]}
                        onClose={() => setEditing(false)} onSaved={() => void load()} />
                )}
                {data.needs_server_policy && (
                    <Alert severity="warning" sx={{ mt: 1 }}>
                        {t('backups.card.needsServerPolicy',
                            'This host is the SysManage server, backed up as an ordinary host: its database is stopped for each backup, and OpenBAO\'s unseal key is copied into it. Configure backs it up as the server instead.')}
                    </Alert>
                )}
                {changes && <BackupChangesDialog hostId={hostId} fqdn={data.fqdn} onClose={() => setChanges(false)} />}
                {restoring && (
                    <RestoreFilesDialog open hostId={hostId} fqdn={data.fqdn}
                        canBrowse={!!data.policy?.abilities?.includes('list')}
                        canPackages={proLicensed && !!data.policy?.abilities?.includes('packages')}
                        offsite={data.offsite}
                        onClose={() => setRestoring(false)} />
                )}
            </CardContent>
        </Card>
    );
};

export default HostBackupCard;
