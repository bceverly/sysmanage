// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The backup target (Phase 24): where repositories live, the storage host
// that maintains them, and whether each capture is sealed (a ZFS snapshot or
// a read-only btrfs snapshot).  Community has one target.  The storage
// side's status and warnings are in BackupStorageStatus.

import React, { useEffect, useState } from 'react';
import {
    Accordion,
    AccordionDetails,
    AccordionSummary,
    Alert,
    Box,
    Button,
    Card,
    CardContent,
    Chip,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormControl,
    InputLabel,
    MenuItem,
    Select,
    Stack,
    TextField,
    Typography,
} from '@mui/material';
import StorageIcon from '@mui/icons-material/Storage';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import AsyncButton from '../AsyncButton';
import { saveTarget, setDefaultTarget } from '../../Services/backups';
import type { BackupHost, BackupTarget, TargetInput } from '../../Services/backups';
import { apiDetail, reasonLabel } from './backupLabels';
import BackupStorageStatus from './BackupStorageStatus';
import BackupTransport, { TransportDialog } from './BackupTransport';
import BackupProxyBandwidth, { BandwidthDialog } from './BackupProxyBandwidth';
import { TargetOffsite } from './BackupOffsite';
import BackupTargetQuota from './BackupTargetQuota';

// Whether the card's details are open, per viewer (a convenience only).
const DETAILS_KEY = 'sysmanage.backups.targetDetailsOpen';

const readOpen = (): boolean => {
    try {
        return globalThis.localStorage?.getItem(DETAILS_KEY) === '1';
    } catch {
        return false;
    }
};

const writeOpen = (open: boolean): void => {
    try {
        globalThis.localStorage?.setItem(DETAILS_KEY, open ? '1' : '0');
    } catch {
        // private window or blocked storage: it just opens closed next time
    }
};

const EMPTY: TargetInput = {
    name: '',
    location: null,
    host_mount_point: '/mnt/backups',
    storage_host_id: null,
    storage_path: '/srv/backups/restate',
    max_concurrent: 2,
    max_concurrent_verify: 1,
    seal_mode: 'none',
    zfs_dataset: null,
    btrfs_snapshot_dir: null,
    service_account: null,
    seal_keep_days: 14,
    space_low_percent: 85,
    space_critical_percent: 95,
    cache_budget_gb: 20,
};

const toInput = (target: BackupTarget | null): TargetInput =>
    target
        ? {
              name: target.name,
              location: target.location ?? null,
              host_mount_point: target.host_mount_point,
              storage_host_id: target.storage_host_id,
              storage_path: target.storage_path,
              max_concurrent: target.max_concurrent,
              max_concurrent_verify: target.max_concurrent_verify,
              seal_mode: target.seal_mode,
              zfs_dataset: target.zfs_dataset,
              btrfs_snapshot_dir: target.btrfs_snapshot_dir,
              service_account: target.service_account ?? null,
              seal_keep_days: target.seal_keep_days ?? 14,
              space_low_percent: target.space_low_percent ?? 85,
              space_critical_percent: target.space_critical_percent ?? 95,
              cache_budget_gb: target.cache_budget_gb ?? 20,
          }
        : EMPTY;

export const TargetDialog: React.FC<{
    open: boolean;
    target: BackupTarget | null;
    hosts: BackupHost[];
    onClose: () => void;
    onSaved: () => void;
}> = ({ open, target, hosts, onClose, onSaved }) => {
    const { t } = useTranslation();
    const [form, setForm] = useState<TargetInput>(toInput(target));
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (open) {
            setForm(toInput(target));
            setError(null);
        }
    }, [open, target]);

    const set = (patch: Partial<TargetInput>) => setForm(f => ({ ...f, ...patch }));
    // On the operator's pool its paths are the operator's (multi-tenancy).
    const pooled = Boolean(target?.pool_id);
    const lockedHelp = t('backups.target.poolLocked', "Set by your provider's storage pool; it cannot be changed.");

    const save = async () => {
        try {
            await saveTarget(
                {
                    ...form,
                    storage_host_id: form.storage_host_id || null,
                    zfs_dataset: form.zfs_dataset || null,
                    btrfs_snapshot_dir: form.btrfs_snapshot_dir || null,
                    service_account: form.service_account || null,
                },
                target?.id,
            );
            onSaved();
            onClose();
        } catch (err) {
            setError(apiDetail(err, t('backups.target.saveError', 'The target could not be saved.')));
        }
    };

    return (
        <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
            <DialogTitle>{t('backups.target.dialogTitle', 'Backup target')}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    {error && <Alert severity="error">{error}</Alert>}
                    <TextField label={t('backups.target.name', 'Name')} value={form.name}
                        onChange={e => set({ name: e.target.value })} required />
                    <TextField label={t('backups.target.location', 'Location (optional)')}
                        value={form.location ?? ''} onChange={e => set({ location: e.target.value || null })}
                        helperText={t('backups.target.locationHelp', 'Where it is: a site, room or building.')} />
                    <TextField label={t('backups.target.hostMountPoint', 'Mount point on each host')}
                        value={form.host_mount_point} onChange={e => set({ host_mount_point: e.target.value })}
                        disabled={pooled}
                        helperText={pooled ? lockedHelp : t('backups.target.hostMountPointHelpProxy',
                            'Each host writes only its own repository, through restate-proxy.')}
                        required />
                    <FormControl fullWidth>
                        <InputLabel id="backup-storage-host">{t('backups.target.storageHost', 'Storage host')}</InputLabel>
                        <Select labelId="backup-storage-host" label={t('backups.target.storageHost', 'Storage host')}
                            value={form.storage_host_id ?? ''} onChange={e => set({ storage_host_id: e.target.value || null })}>
                            <MenuItem value="">{t('backups.target.noStorageHost', 'None')}</MenuItem>
                            {hosts.map(h => <MenuItem key={h.host_id} value={h.host_id}>{h.fqdn}</MenuItem>)}
                        </Select>
                    </FormControl>
                    <TextField label={t('backups.target.storagePath', 'Path on the storage host')}
                        value={form.storage_path ?? ''} onChange={e => set({ storage_path: e.target.value || null })}
                        disabled={pooled}
                        helperText={pooled ? lockedHelp : t('backups.target.storagePathHelp',
                            'The storage host prunes, checks and seals here; backed-up hosts never prune.')} />
                    <TextField type="number" label={t('backups.target.maxConcurrent', 'Backups at the same time')}
                        value={form.max_concurrent} slotProps={{ htmlInput: { min: 1, max: 50 } }}
                        onChange={e => set({ max_concurrent: Number(e.target.value) })} />
                    <TextField type="number"
                        label={t('backups.target.maxConcurrentVerify', 'Verifications at the same time on the storage host')}
                        value={form.max_concurrent_verify} slotProps={{ htmlInput: { min: 1, max: 50 } }}
                        helperText={t('backups.target.maxConcurrentVerifyHelp',
                            'Each verification reads a whole repository back; more at once makes each one slower.')}
                        onChange={e => set({ max_concurrent_verify: Number(e.target.value) })} />
                    <FormControl fullWidth>
                        <InputLabel id="backup-seal-mode">{t('backups.target.sealMode', 'Seal each backup')}</InputLabel>
                        <Select labelId="backup-seal-mode" label={t('backups.target.sealMode', 'Seal each backup')}
                            value={form.seal_mode} onChange={e => set({ seal_mode: e.target.value })}>
                            <MenuItem value="none">{t('backups.target.sealNone', 'Do not seal')}</MenuItem>
                            <MenuItem value="zfs_snapshot">{t('backups.target.sealZfs', 'ZFS snapshot')}</MenuItem>
                            <MenuItem value="btrfs_snapshot">
                                {t('backups.target.sealBtrfs', 'btrfs snapshot (read-only)')}
                            </MenuItem>
                        </Select>
                    </FormControl>
                    {form.seal_mode === 'btrfs_snapshot' && (
                        <TextField label={t('backups.target.btrfsSnapshotDir', 'Snapshot directory on the storage host')}
                            value={form.btrfs_snapshot_dir ?? ''} placeholder="/srv/backups/.snapshots"
                            onChange={e => set({ btrfs_snapshot_dir: e.target.value || null })} required
                            helperText={t('backups.target.btrfsHelp',
                                'The repositories must sit on a btrfs subvolume; snapshots go to a directory on the same filesystem, outside the subvolume.')} />
                    )}
                    <Stack direction="row" spacing={2}>
                        <TextField type="number" fullWidth label={t('backups.target.spaceLow', 'Warn when the storage is this full (%)')}
                            value={form.space_low_percent ?? ''} slotProps={{ htmlInput: { min: 50, max: 99 } }}
                            onChange={e => set({ space_low_percent: e.target.value === '' ? null : Number(e.target.value) })} />
                        <TextField type="number" fullWidth label={t('backups.target.spaceCritical', 'Critical when the storage is this full (%)')}
                            value={form.space_critical_percent ?? ''} slotProps={{ htmlInput: { min: 51, max: 100 } }}
                            onChange={e => set({ space_critical_percent: e.target.value === '' ? null : Number(e.target.value) })} />
                    </Stack>
                    <TextField type="number" label={t('backups.target.cacheBudget', 'Write cache budget per host (GB)')}
                        value={form.cache_budget_gb ?? ''} slotProps={{ htmlInput: { min: 1, max: 10000 } }}
                        onChange={e => set({ cache_budget_gb: e.target.value === '' ? null : Number(e.target.value) })}
                        helperText={t('backups.target.cacheBudgetHelp',
                            'restate keeps an unencrypted write cache on each host of an encrypted repository; a host over this is flagged.')} />
                    <TextField label={t('backups.target.serviceAccount', 'Backup account on the storage host')}
                        value={form.service_account ?? ''} placeholder="restate"
                        onChange={e => set({ service_account: e.target.value || null })}
                        helperText={t('backups.target.serviceAccountHelp',
                            'Every host\'s export maps to this account and its group. Default: restate.')} />
                    {form.seal_mode === 'zfs_snapshot' && (
                        <TextField label={t('backups.target.zfsDataset', 'ZFS dataset')} value={form.zfs_dataset ?? ''}
                            onChange={e => set({ zfs_dataset: e.target.value || null })} required
                            disabled={pooled} helperText={pooled ? lockedHelp : undefined} />
                    )}
                    {form.seal_mode !== 'none' && (
                        <TextField type="number" label={t('backups.target.sealKeepDays', 'Keep sealed snapshots for (days)')}
                            value={form.seal_keep_days ?? ''} slotProps={{ htmlInput: { min: 1, max: 3650 } }}
                            onChange={e => set({ seal_keep_days: e.target.value === '' ? null : Number(e.target.value) })}
                            helperText={t('backups.target.sealKeepHelp',
                                'The storage host removes older sealed snapshots itself; the newest is always kept.')} />
                    )}
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <AsyncButton variant="contained" onClick={save}
                    disabled={!form.name.trim() || !form.host_mount_point.trim()}>
                    {t('common.save', 'Save')}
                </AsyncButton>
            </DialogActions>
        </Dialog>
    );
};

const keptFor = (t: TFunction, target: BackupTarget): string =>
    `${t('backups.target.sealKeepDays', 'Keep sealed snapshots for (days)')}: ${target.seal_keep_days ?? 14}`;

const sealDescription = (t: TFunction, target: BackupTarget): string => {
    switch (target.seal_mode) {
        case 'zfs_snapshot':
            return `${t('backups.target.sealZfs', 'ZFS snapshot')} (${target.zfs_dataset}) - ${keptFor(t, target)}`;
        case 'btrfs_snapshot':
            return `${t('backups.target.sealBtrfs', 'btrfs snapshot (read-only)')} (${target.btrfs_snapshot_dir}) - ${keptFor(t, target)}`;
        default:
            return t('backups.target.sealNone', 'Do not seal');
    }
};

const BackupTargetCard: React.FC<{
    target: BackupTarget | null;
    hosts: BackupHost[];
    versions: string[];
    canManage: boolean;
    onChanged: () => void;
    /** There is more than one target (27.3): name the default. */
    several?: boolean;
    /** The Enterprise engine is licensed: another target may become the default. */
    canMakeDefault?: boolean;
    /** Every target, for the off-site copy (27.3). */
    targets?: BackupTarget[];
}> = ({ target, hosts, versions, canManage, onChanged, several = false, canMakeDefault = false, targets = [] }) => {
    const { t } = useTranslation();
    const [defaultError, setDefaultError] = useState<string | null>(null);
    const makeDefault = async () => {
        if (!target) return;
        setDefaultError(null);
        try {
            await setDefaultTarget(target.id);
            onChanged();
        } catch (err) {
            setDefaultError(apiDetail(err, t('backups.targets.defaultError', 'The default target could not be changed.')));
        }
    };
    const [open, setOpen] = useState(false);
    const [transportOpen, setTransportOpen] = useState(false);
    const [bandwidthOpen, setBandwidthOpen] = useState(false);
    const [detailsOpen, setDetailsOpen] = useState(readOpen);
    const onProxy = target?.transport?.transport === 'proxy';
    const bandwidth = target?.proxy_bandwidth;
    const canChangeBandwidth = onProxy && !!bandwidth && (bandwidth.licensed || bandwidth.rules.length > 0);
    return (
        <Card variant="outlined" sx={{ mb: 2 }}>
            <CardContent sx={{ pb: 1, '&:last-child': { pb: 1 } }}>
                {/* The name and what matters at a glance; every change top right. */}
                <Stack
                    direction={{ xs: 'column', sm: 'row' }}
                    spacing={1}
                    sx={{
                        alignItems: { sm: 'center' },
                        mb: 1
                    }}>
                    <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexGrow: 1, minWidth: 0 }}>
                        <StorageIcon />
                        <Typography variant="h6" noWrap>
                            {target ? target.name : t('backups.target.none', 'No backup target yet')}
                        </Typography>
                        {target?.location && (
                            <Typography variant="body2" noWrap sx={{ color: 'text.secondary' }}>{target.location}</Typography>
                        )}
                        {several && target?.is_default && (
                            <Chip size="small" color="primary" variant="outlined"
                                label={t('backups.targets.default', 'Default for new hosts')} />
                        )}
                        {several && target && (
                            <Typography variant="body2" noWrap sx={{ color: 'text.secondary' }}>
                                {t('backups.targets.hostCount', 'Hosts: {{n}}', { n: target.hosts ?? 0 })}
                            </Typography>
                        )}
                    </Stack>
                    {canManage && (
                        <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                            {target && (
                                <Button variant="outlined" size="small" onClick={() => setTransportOpen(true)}>
                                    {t('backups.target.changeTransport', 'Change how hosts reach storage')}
                                </Button>
                            )}
                            {target && canChangeBandwidth && (
                                <Button variant="outlined" size="small" onClick={() => setBandwidthOpen(true)}>
                                    {t('backups.target.changeBandwidth', 'Change bandwidth limits')}
                                </Button>
                            )}
                            {several && target && !target.is_default && canMakeDefault && (
                                <Button variant="outlined" size="small" onClick={makeDefault}>
                                    {t('backups.targets.makeDefault', 'Make default')}
                                </Button>
                            )}
                            <Button variant="outlined" size="small" onClick={() => setOpen(true)}>
                                {target ? t('backups.target.edit', 'Edit target') : t('backups.target.add', 'Set up target')}
                            </Button>
                        </Stack>
                    )}
                </Stack>
                {defaultError && <Alert severity="error" sx={{ mb: 1 }}>{defaultError}</Alert>}
                {!target && (
                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                        {t('backups.target.introProxy',
                            'Every host reaches one storage host through restate-proxy. Hosts only add to their own repository; the storage host seals, prunes and checks.')}
                    </Typography>
                )}
                {target && (
                    <Box>
                        <Typography variant="body2">
                            {t('backups.target.storageHost', 'Storage host')}:{' '}
                            {target.storage_hostname
                                ? <>{target.storage_hostname} <code>{target.storage_path}</code></>
                                : t('backups.target.noStorageHost', 'None')}
                            {target.storage_reason && target.storage_hostname && ` (${reasonLabel(t, target.storage_reason)})`}
                        </Typography>
                        <BackupTransport target={target} canManage={canManage} onChanged={onChanged} inline={false} />
                        <TargetOffsite target={target} targets={targets}
                            canChange={canManage && canMakeDefault} onChanged={onChanged} />
                        <BackupTargetQuota target={target} />
                        <BackupStorageStatus target={target} hosts={hosts} canManage={canManage} part="warnings"
                            onChanged={onChanged} />
                        <Accordion disableGutters elevation={0} expanded={detailsOpen}
                            onChange={(_e, expanded) => { setDetailsOpen(expanded); writeOpen(expanded); }}
                            sx={{ mt: 1, bgcolor: 'transparent', '&::before': { display: 'none' } }}>
                            <AccordionSummary expandIcon={<ExpandMoreIcon />} sx={{ px: 0, minHeight: 0 }}
                                aria-controls={`backup-target-details-${target.id}`} id={`backup-target-details-header-${target.id}`}>
                                <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                                    {t('backups.target.details', 'Details')}
                                </Typography>
                            </AccordionSummary>
                            <AccordionDetails sx={{ px: 0, pt: 0 }} id={`backup-target-details-${target.id}`}>
                                <Typography variant="body2">
                                    {t('backups.target.mountedAt', 'Hosts mount it at')}: <code>{target.host_mount_point}</code>
                                </Typography>
                                <BackupProxyBandwidth target={target} canManage={canManage} onChanged={onChanged} inline={false} />
                                <Typography variant="body2">
                                    {t('backups.target.sealMode', 'Seal each backup')}:{' '}
                                    {sealDescription(t, target)}
                                </Typography>
                                <Typography variant="body2">
                                    {t('backups.target.signing', 'Sign each snapshot')}:{' '}
                                    {target.signing
                                        ? t('backups.target.signingOn', 'On, key {{fingerprint}}', { fingerprint: target.signing.fingerprint })
                                        : t('backups.target.signingOff', 'Off (Professional+)')}
                                </Typography>
                                {onProxy && target.storage_restate_proxy_version && (
                                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                                        {t('backups.target.proxyVersion', 'restate-proxy {{version}} on {{host}}', {
                                            version: target.storage_restate_proxy_version,
                                            host: target.storage_hostname,
                                        })}
                                    </Typography>
                                )}
                                {versions.length > 0 && (
                                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                                        {t('backups.target.restateVersions', 'restate versions in use')}: {versions.join(', ')}
                                    </Typography>
                                )}
                                <BackupStorageStatus target={target} hosts={hosts} canManage={canManage} part="details" />
                            </AccordionDetails>
                        </Accordion>
                        <TransportDialog open={transportOpen} target={target} onClose={() => setTransportOpen(false)} onSaved={onChanged} />
                        {canChangeBandwidth && (
                            <BandwidthDialog open={bandwidthOpen} target={target} onClose={() => setBandwidthOpen(false)} onSaved={onChanged} />
                        )}
                    </Box>
                )}
                <TargetDialog open={open} target={target} hosts={hosts} onClose={() => setOpen(false)} onSaved={onChanged} />
            </CardContent>
        </Card>
    );
};

export default BackupTargetCard;
