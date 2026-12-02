// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Turn on (or change) iCloud Drive, Contacts, Calendars or Notes for one
// account (ROADMAP 27.5): its schedule, and for Notes the Mac that exports
// them.  Each kind says plainly what it needs.

import React, { useEffect, useState } from 'react';
import {
    Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle,
    FormControlLabel, MenuItem, Stack, Switch, TextField,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { setCloudKind } from '../../Services/cloudBackup';
import type { CloudAccount, CloudKindName, CloudOverview } from '../../Services/cloudBackup';
import { apiDetail } from '../Backups/backupLabels';
import { kindLabel } from './cloudBackupLabels';

interface Props {
    open: boolean;
    kind: CloudKindName | null;
    account: CloudAccount;
    data: CloudOverview;
    onClose: () => void;
    onSaved: () => void;
}

const numberOr = (text: string, fallback: number): number => {
    const value = Number.parseInt(text, 10);
    return Number.isFinite(value) ? value : fallback;
};

const KindHelp: React.FC<{ kind: CloudKindName }> = ({ kind }) => {
    const { t } = useTranslation();
    const text: Record<CloudKindName, string> = {
        drive: t('cloudBackup.kind.helpDrive',
            'iCloud Drive is copied to the backup storage with rclone. It needs the Apple ID password and a two-factor sign-in (Connect), which Apple ends after about 30 days: SysManage warns before then. With Advanced Data Protection on, turn on "Access iCloud Data on the Web" first. Nothing is ever deleted in iCloud or on the storage.'),
        contacts: t('cloudBackup.kind.helpContacts',
            'Contacts are copied over CardDAV with vdirsyncer, one .vcf file per contact, using an app-specific password (no two-factor code, and it works with Advanced Data Protection on). Contacts deleted in iCloud are kept on the storage.'),
        calendars: t('cloudBackup.kind.helpCalendars',
            'Calendars are copied over CalDAV with vdirsyncer, one .ics file per event, using an app-specific password (no two-factor code, and it works with Advanced Data Protection on). Events deleted in iCloud are kept on the storage.'),
        notes: t('cloudBackup.kind.helpNotes',
            'iCloud has no way to download notes, so a managed Mac signed into this Apple ID exports them, one Markdown file per note with its attachments, into its own folder that the Mac\'s backups carry. The agent there needs Full Disk Access; locked notes are left out until they are unlocked.'),
    };
    return <Alert severity="info">{text[kind]}</Alert>;
};

const CloudKindDialog: React.FC<Props> = ({ open, kind, account, data, onClose, onSaved }) => {
    const { t } = useTranslation();
    const current = kind ? account.kinds?.[kind] ?? null : null;
    const [enabled, setEnabled] = useState(true);
    const [intervalHours, setIntervalHours] = useState('24');
    const [windowStart, setWindowStart] = useState('');
    const [mac, setMac] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    useEffect(() => {
        if (!open) return;
        setEnabled(current?.enabled ?? true);
        setIntervalHours(String(current?.interval_hours ?? 24));
        setWindowStart(current?.window_start_hour == null ? '' : String(current.window_start_hour));
        setMac(current?.export_host_id ?? '');
        setError('');
    }, [open, current]);

    if (!kind) return null;
    const macs = data.notes_macs ?? [];
    const save = async () => {
        setBusy(true);
        setError('');
        try {
            await setCloudKind(account.id, kind, {
                enabled,
                interval_hours: numberOr(intervalHours, 24),
                window_start_hour: windowStart === '' ? null : numberOr(windowStart, 0),
                ...(kind === 'notes' ? { export_host_id: mac || null } : {}),
            });
            onSaved();
        } catch (err) {
            setError(apiDetail(err, t('cloudBackup.kind.saveFailed', 'The settings could not be saved.')));
        } finally {
            setBusy(false);
        }
    };
    const ready = kind !== 'notes' || mac !== '';

    return (
        <Dialog open={open} onClose={busy ? undefined : onClose} maxWidth="sm" fullWidth>
            <DialogTitle>
                {t('cloudBackup.kind.dialogTitle', '{{kind}} for {{account}}', { kind: kindLabel(t, kind), account: account.display_name })}
            </DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    <KindHelp kind={kind} />
                    {kind === 'notes' && (
                        <TextField select label={t('cloudBackup.kind.mac', 'Mac signed into this Apple ID')} value={mac}
                            onChange={e => setMac(e.target.value)} required
                            helperText={macs.length === 0
                                ? t('cloudBackup.kind.noMacs', 'No managed Mac can export notes yet: add the Mac signed into this Apple ID to SysManage first.')
                                : t('cloudBackup.kind.macHelp', 'Set the schedule so the export runs before this Mac\'s nightly backup.')}
                            slotProps={{ htmlInput: { 'data-testid': 'cloud-kind-mac' } }}>
                            {macs.map(host => (
                                <MenuItem key={host.id} value={host.id} disabled={host.supported === false}>{host.fqdn}</MenuItem>
                            ))}
                        </TextField>
                    )}
                    <Stack direction="row" spacing={2}>
                        <TextField type="number" label={t('cloudBackup.account.interval', 'Every (hours)')} value={intervalHours}
                            onChange={e => setIntervalHours(e.target.value)} slotProps={{ htmlInput: { min: 1, max: 720 } }} fullWidth />
                        <TextField type="number" label={t('cloudBackup.account.windowStart', 'Window start (UTC hour, optional)')}
                            value={windowStart} onChange={e => setWindowStart(e.target.value)}
                            slotProps={{ htmlInput: { min: 0, max: 23 } }} fullWidth />
                    </Stack>
                    <FormControlLabel control={<Switch checked={enabled} onChange={e => setEnabled(e.target.checked)} />}
                        label={t('cloudBackup.account.enabled', 'Download on schedule')} />
                    {error && <Alert severity="error">{error}</Alert>}
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose} disabled={busy}>{t('common.cancel', 'Cancel')}</Button>
                <Button variant="contained" onClick={() => void save()} disabled={busy || !ready} data-testid="cloud-kind-save">
                    {t('common.save', 'Save')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

export default CloudKindDialog;
