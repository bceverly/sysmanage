// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// One host's backup policy (Phase 24): how often, when, how many snapshots
// the storage host keeps (and, Pro+, how many daily / weekly / monthly), how often it checks the repository, which
// services restate pauses while it reads, and which paths to also back up
// or leave out (one restate pattern per line; leave-outs win).

import React, { useEffect, useState } from 'react';
import TargetPicker from './TargetPicker';
import {
    Alert,
    Autocomplete,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormControlLabel,
    Stack,
    Switch,
    TextField,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import AsyncButton from '../AsyncButton';
import {
    savePolicy, type BackupPolicy, type PolicyInput, type PolicySource,
} from '../../Services/backups';
import { apiDetail } from './backupLabels';
import RetentionFields from './RetentionFields';
import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { VerificationField } from './VerificationStatus';
import { NetworkMountsNote } from './NetworkMountsNote';
import { localWindow } from './windowLocalTime';
import { OwnPolicyNote, TagPolicyNote } from './PolicySource';

// Sane defaults for a NEW policy (Bryan, 2026-10-29).  Community has only
// keep-last, so a month of daily backups; with the Pro+ engine,
// grandfather-father-son: the newest 7, then the newest of each of the last
// 14 days, 8 weeks, 12 months and 3 years.
// restate deduplicates, so the extra snapshots cost only what changed.
export const DEFAULTS: PolicyInput = {
    enabled: true,
    interval_hours: 24,
    window_start_hour: null,
    keep_last: 30,
    keep_daily: 0,
    keep_weekly: 0,
    keep_monthly: 0,
    keep_yearly: 0,
    verify_interval_days: 0,
    check_interval_days: 7,
    quiesce: false,
    quiesce_with: [],
    keep_paths: [],
    skip_paths: [],
};

const lines = (text: string): string[] =>
    text.split('\n').map(line => line.trim()).filter(Boolean);

const toInput = (policy: BackupPolicy | null): PolicyInput =>
    policy
        ? {
              enabled: policy.enabled,
              interval_hours: policy.interval_hours,
              window_start_hour: policy.window_start_hour,
              keep_last: policy.keep_last,
              keep_daily: policy.keep_daily ?? 0,
              keep_weekly: policy.keep_weekly ?? 0,
              keep_monthly: policy.keep_monthly ?? 0,
              keep_yearly: policy.keep_yearly ?? 0,
              verify_interval_days: policy.verify_interval_days ?? 0,
              check_interval_days: policy.check_interval_days,
              quiesce: policy.quiesce,
              quiesce_with: policy.quiesce_with,
              keep_paths: policy.keep_paths ?? [],
              skip_paths: policy.skip_paths ?? [],
          }
        : DEFAULTS;

export const GFS_DEFAULTS: Partial<PolicyInput> = {
    keep_last: 7,
    keep_daily: 14,
    keep_weekly: 8,
    keep_monthly: 12,
    keep_yearly: 3,
    // Scheduled verification on, monthly: off by default, new hosts were
    // never proven restorable (production, 2026-12-05).
    verify_interval_days: 30,
};

// The pause hooks restate ships.  A host lists the ones whose service it
// has only once its restate has reported (after the first Save), so until
// then these are offered (Bryan, 2026-10-29: mail showed nothing).
export const BUILTIN_HOOKS = ['docker', 'libvirt', 'lxd', 'mongodb', 'mysql', 'nextcloud',
    'postgresql', 'redis', 'unifi'];

const BackupPolicyDialog: React.FC<{
    open: boolean;
    hostId: string;
    fqdn: string;
    policy: BackupPolicy | null;
    /** Where its settings come from (24.6); a tag policy gets a note. */
    source?: PolicySource | null;
    /** It has snapshots: choosing another target moves them first (27.3). */
    hasBackups?: boolean;
    onClose: () => void;
    onSaved: () => void;
}> = ({ open, hostId, fqdn, policy, source, hasBackups, onClose, onSaved }) => {
    const { t, i18n } = useTranslation();
    const gfsLicensed = useModuleLicensed('backup_engine');
    const initial = (): PolicyInput =>
        policy === null && gfsLicensed ? { ...DEFAULTS, ...GFS_DEFAULTS } : toInput(policy);
    const [form, setForm] = useState<PolicyInput>(initial());
    const [hooks, setHooks] = useState<string[]>([]);
    // A name typed but not yet turned into a chip (no Enter): saved too, so
    // typing "mysql" and clicking Save keeps it (Bryan, 2026-10-29).
    const [typed, setTyped] = useState('');
    const [keep, setKeep] = useState('');
    const [skip, setSkip] = useState('');
    const [error, setError] = useState<string | null>(null);
    // Its target (27.3): the one it has, else the default ('').
    const [target, setTarget] = useState('');

    useEffect(() => {
        if (open) {
            setTarget(policy?.target_id ?? '');
            const input = initial();
            setForm(input);
            setHooks(input.quiesce_with);
            setTyped('');
            setKeep(input.keep_paths.join('\n'));
            setSkip(input.skip_paths.join('\n'));
            setError(null);
        }
    }, [open, policy, gfsLicensed]); // eslint-disable-line react-hooks/exhaustive-deps

    const set = (patch: Partial<PolicyInput>) => setForm(f => ({ ...f, ...patch }));
    const available = policy?.available_hooks ?? [];
    const offered = available.length ? available : BUILTIN_HOOKS;
    const number = (value: string) => (value === '' ? 0 : Number(value));

    const save = async () => {
        const quiesce_with = [...hooks, typed].map(h => h.trim())
            .filter((h, i, all) => h && all.indexOf(h) === i);
        try {
            await savePolicy(hostId, {
                ...form,
                target_id: target || null,
                quiesce_with,
                keep_paths: lines(keep),
                skip_paths: lines(skip),
            });
            onSaved();
            onClose();
        } catch (err) {
            setError(apiDetail(err, t('backups.policy.saveError', 'The backup policy could not be saved.')));
        }
    };

    const local = localWindow(form.window_start_hour, i18n.language);
    const windowHelp = [
        t('backups.policy.windowHelp', 'Backups start only in the six hours from this hour.'),
        local ? t('backups.policy.windowLocal', 'In your time zone: {{start}} to {{end}}.', local) : '',
    ].filter(Boolean).join(' ');

    return (
        <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
            <DialogTitle>{t('backups.policy.title', 'Backup policy for {{host}}', { host: fqdn })}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    {error && <Alert severity="error">{error}</Alert>}
                    <TagPolicyNote source={source} />
                    <OwnPolicyNote source={source} />
                    <TargetPicker value={target} onChange={setTarget} current={policy?.target_id} />
                    {hasBackups && policy && target && target !== policy.target_id && (
                        <Alert severity="info" data-testid="backup-move-note">
                            {t('backups.move.note', 'This host\'s backups are copied to the new target first. It keeps backing up to its current target until the copy has been checked, then switches. Its old repository is kept for at least 14 days.')}
                        </Alert>
                    )}
                    <FormControlLabel
                        control={<Switch checked={form.enabled} onChange={e => set({ enabled: e.target.checked })} />}
                        label={t('backups.policy.enabled', 'Back up this host on a schedule')}
                    />
                    <TextField type="number" label={t('backups.policy.intervalHours', 'Every (hours)')}
                        value={form.interval_hours} slotProps={{ htmlInput: { min: 1, max: 720 } }}
                        onChange={e => set({ interval_hours: number(e.target.value) })} />
                    <TextField type="number" label={t('backups.policy.windowStart', 'Start hour (UTC, optional)')}
                        value={form.window_start_hour ?? ''} slotProps={{ htmlInput: { min: 0, max: 23 } }}
                        helperText={windowHelp}
                        onChange={e => set({ window_start_hour: e.target.value === '' ? null : Number(e.target.value) })} />
                    <TextField type="number" label={t('backups.policy.keepLast', 'Snapshots to keep')}
                        value={form.keep_last} slotProps={{ htmlInput: { min: 1, max: 1000 } }}
                        onChange={e => set({ keep_last: number(e.target.value) })} />
                    <RetentionFields hostId={hostId} hasPolicy={policy !== null}
                        counts={{ keep_last: form.keep_last, keep_daily: form.keep_daily,
                            keep_weekly: form.keep_weekly, keep_monthly: form.keep_monthly,
                            keep_yearly: form.keep_yearly }}
                        onChange={counts => set(counts)} />
                    <TextField type="number" label={t('backups.policy.checkDays', 'Check the repository every (days)')}
                        value={form.check_interval_days} slotProps={{ htmlInput: { min: 1, max: 90 } }}
                        onChange={e => set({ check_interval_days: number(e.target.value) })} />
                    <VerificationField days={form.verify_interval_days ?? 0}
                        onChange={days => set({ verify_interval_days: days })} />
                    <FormControlLabel
                        control={<Switch checked={form.quiesce} onChange={e => set({ quiesce: e.target.checked })} />}
                        label={t('backups.policy.quiesce', 'Pause services while reading their data')}
                    />
                    {form.quiesce && (
                        // The hooks restate found on this host (2.1+), else
                        // the built-in ones, and any name typed in.
                        <Autocomplete multiple freeSolo options={offered}
                            value={hooks} onChange={(_e, value) => { setHooks(value); setTyped(''); }}
                            inputValue={typed} onInputChange={(_e, value) => setTyped(value)}
                            renderInput={params => (
                                <TextField {...params} label={t('backups.policy.quiesceWithPick', 'Services to pause')}
                                    helperText={available.length
                                        ? t('backups.policy.quiesceFound', 'Found on this host: {{hooks}}', { hooks: available.join(', ') })
                                        : t('backups.policy.quiesceBuiltin',
                                            'This host has not reported which it has yet. Pick its database or app; mysql also covers MariaDB.')} />
                            )} />
                    )}
                    <TextField multiline minRows={2} label={t('backups.policy.skipPaths', 'Leave out (one path pattern per line)')}
                        value={skip} onChange={e => setSkip(e.target.value)}
                        helperText={t('backups.policy.skipHelp',
                            'For example: /home/*/.local/share/Trash or **/previews. Caches, Downloads and build output are already left out.')} />
                    <TextField multiline minRows={2} label={t('backups.policy.keepPaths', 'Also back up (one path pattern per line)')}
                        value={keep} onChange={e => setKeep(e.target.value)}
                        helperText={t('backups.policy.keepHelp',
                            'Paths the built-in rules leave out, such as /home/*/Downloads. A path matched by a leave-out pattern is still left out.')} />
                    <NetworkMountsNote mounts={policy?.network_mounts} />
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <AsyncButton variant="contained" onClick={save}>{t('common.save', 'Save')}</AsyncButton>
            </DialogActions>
        </Dialog>
    );
};

export default BackupPolicyDialog;
