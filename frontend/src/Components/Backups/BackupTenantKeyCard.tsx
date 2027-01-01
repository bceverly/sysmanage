// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A tenant's own backup key on a multi-tenant server: the tenant gives the
// PUBLIC half, new repositories are encrypted to it, and the operator
// running the service cannot read them.  Restores take the tenant's secret
// key by hand (the tenant restore runbook).  An optional escrow copy, sealed
// on the tenant's own machine to the operator's escrow key, is the only way
// back from a lost key; without one the card says so.

import React, { useCallback, useEffect, useState } from 'react';
import {
    Alert, Button, Card, CardContent, Checkbox, Dialog, DialogActions, DialogContent,
    DialogTitle, FormControlLabel, Stack, TextField, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
    getTenantKey, removeTenantKeyEscrow, retireTenantKey, saveTenantKey, saveTenantKeyEscrow,
    TenantKeyStatus,
} from '../../Services/backupTenantKey';
import { apiDetail } from './backupLabels';
import BackupKeyHostSection from './BackupKeyHostSection';

interface Props {
    canManage: boolean;
    refreshKey?: number;
}

type Save = (action: () => Promise<TenantKeyStatus>) => Promise<boolean>;

// eslint-disable-next-line i18next/no-literal-string -- OpenPGP is a standard's name
const kindLabel = (t: TFunction, kind: string): string => (kind === 'post-quantum'
    ? t('backups.tenantKey.kindPq', 'post-quantum') : 'OpenPGP');

const SetKeyDialog: React.FC<{ open: boolean; onClose: () => void; save: Save }> = ({ open, onClose, save }) => {
    const { t } = useTranslation();
    const [key, setKey] = useState('');
    const [understood, setUnderstood] = useState(false);
    const submit = async () => {
        if (await save(() => saveTenantKey(key, understood))) {
            setKey('');
            setUnderstood(false);
            onClose();
        }
    };
    return (
        <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
            <DialogTitle>{t('backups.tenantKey.setTitle', 'Set your backup key')}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    <TextField multiline minRows={6} value={key} onChange={e => setKey(e.target.value)}
                        label={t('backups.tenantKey.publicKey', 'Your PUBLIC key (OpenPGP, or a restate post-quantum .pub)')}
                        helperText="gpg --armor --export backup@example.com" />
                    <Alert severity="warning">
                        {t('backups.tenantKey.lostWarning',
                            'SysManage keeps only the public key. If your secret key is lost, nobody, not even the operator, can restore backups encrypted to it.')}
                    </Alert>
                    <FormControlLabel
                        control={<Checkbox checked={understood} onChange={e => setUnderstood(e.target.checked)} />}
                        label={t('backups.tenantKey.understand', 'I understand that a lost key means backups nobody can restore')} />
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <Button variant="contained" disabled={!key.trim() || !understood} onClick={() => void submit()}>
                    {t('backups.tenantKey.save', 'Save key')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

const EscrowDialog: React.FC<{
    open: boolean; onClose: () => void; save: Save; status: TenantKeyStatus;
}> = ({ open, onClose, save, status }) => {
    const { t } = useTranslation();
    const [sealed, setSealed] = useState('');
    const operator = status.operator_escrow;
    if (!operator) return null;
    const submit = async () => {
        if (await save(() => saveTenantKeyEscrow(sealed))) {
            setSealed('');
            onClose();
        }
    };
    const command = `gpg --armor --export-secret-keys ${status.key?.fingerprint ?? 'KEY'} | gpg --armor --encrypt -r ${operator.fingerprint}`;
    return (
        <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
            <DialogTitle>{t('backups.tenantKey.escrowTitle', 'Leave a sealed copy with the operator')}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    <Typography variant="body2">
                        {t('backups.tenantKey.escrowHelp',
                            'On your own machine, encrypt your secret key to the operator\'s escrow key below and paste the result. SysManage cannot open it; only the operator\'s offline escrow key can, if you ever lose yours. SysManage checks that it is sealed to that key, not what is inside.')}
                    </Typography>
                    <TextField multiline minRows={4} value={operator.public_key} slotProps={{ input: { readOnly: true } }}
                        label={t('backups.tenantKey.operatorKey', 'Operator escrow key {{fingerprint}}', { fingerprint: operator.fingerprint })} />
                    <TextField value={command} slotProps={{ input: { readOnly: true } }}
                        label={t('backups.tenantKey.command', 'Command to run on your own machine')} />
                    <TextField multiline minRows={6} value={sealed} onChange={e => setSealed(e.target.value)}
                        label={t('backups.tenantKey.sealed', 'The sealed copy (-----BEGIN PGP MESSAGE-----)')} />
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <Button variant="contained" disabled={!sealed.trim()} onClick={() => void submit()}>
                    {t('backups.tenantKey.escrowSave', 'Save sealed copy')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

const EscrowLine: React.FC<{ status: TenantKeyStatus; canManage: boolean; onOpen: () => void; save: Save }> = (
    { status, canManage, onOpen, save },
) => {
    const { t } = useTranslation();
    const escrow = status.key?.escrow;
    if (escrow) {
        return (
            <Stack direction="row" spacing={2} sx={{ alignItems: 'center' }}>
                <Typography variant="body2">
                    {t('backups.tenantKey.escrowKept', 'A sealed copy is with the operator (left {{when}} by {{who}}).',
                        { when: escrow.saved_at ?? '', who: escrow.saved_by ?? '' })}
                </Typography>
                {canManage && <Button size="small" onClick={() => void save(removeTenantKeyEscrow)}>
                    {t('backups.tenantKey.escrowRemove', 'Remove sealed copy')}
                </Button>}
            </Stack>
        );
    }
    return (
        <Stack spacing={1}>
            <Alert severity="error">
                {t('backups.tenantKey.noEscrow',
                    'No sealed copy is with the operator: if your secret key is lost, nobody, not even the operator, can restore backups encrypted to it.')}
            </Alert>
            {status.operator_escrow
                ? canManage && <Button size="small" sx={{ alignSelf: 'flex-start' }} onClick={onOpen}>
                    {t('backups.tenantKey.escrowButton', 'Leave a sealed copy with the operator')}
                </Button>
                : <Typography variant="body2" sx={{
                color: "text.secondary"
            }}>
                    {t('backups.tenantKey.noOperatorKey', 'The operator has not set up an escrow key, so no sealed copy can be left.')}
                </Typography>}
        </Stack>
    );
};

const BackupTenantKeyCard: React.FC<Props> = ({ canManage, refreshKey }) => {
    const { t } = useTranslation();
    const [status, setStatus] = useState<TenantKeyStatus | null>(null);
    const [dialog, setDialog] = useState<'' | 'key' | 'escrow'>('');
    const [error, setError] = useState('');

    useEffect(() => {
        let live = true;
        getTenantKey().then(found => { if (live) setStatus(found); }).catch(() => undefined);
        return () => { live = false; };
    }, [refreshKey]);

    const save: Save = useCallback(async action => {
        setError('');
        try {
            setStatus(await action());
            return true;
        } catch (err) {
            setError(apiDetail(err, t('backups.tenantKey.failed', 'The backup key could not be changed.')));
            return false;
        }
    }, [t]);

    if (!status?.applies) return null;
    const key = status.key;
    return (
        <Card variant="outlined" sx={{ mb: 2 }}>
            <CardContent>
                <Stack spacing={1.5}>
                    <Typography variant="h6">{t('backups.tenantKey.title', "Your organization's backup key")}</Typography>
                    <Typography variant="body2">
                        {t('backups.tenantKey.introKeyHost',
                            'Give SysManage the PUBLIC half of a key only your organization holds. Each host then backs up to a new repository encrypted to it, which the operator running this service cannot read. A host\'s earlier repository is never re-encrypted: it stays read-only and restorable as before while it is kept. Restoring, browsing and full verification of the new repositories run on your key host, below, or by hand with your secret key, as the tenant restore runbook describes.')}
                    </Typography>
                    {error && <Alert severity="error">{error}</Alert>}
                    {key
                        ? <Typography variant="body2">
                            {t('backups.tenantKey.current', 'Key {{fingerprint}} ({{kind}}), set {{when}} by {{who}}; {{hosts}} host(s) use it.',
                                { fingerprint: key.fingerprint, kind: kindLabel(t, key.kind), when: key.saved_at ?? '', who: key.saved_by ?? '',
                                    hosts: status.hosts ?? 0 })}
                        </Typography>
                        : <Typography variant="body2" sx={{
                        color: "text.secondary"
                    }}>
                            {t('backups.tenantKey.none', 'No key is set: new repositories are encrypted with keys the service holds.')}
                        </Typography>}
                    {key && (status.waiting ?? 0) > 0 && <Alert severity="info">
                        {t('backups.tenantKey.waiting', 'Hosts still backing up to a repository the service can read: {{waiting}}. Each moves to a new repository on your key at its next backup; a host that still keeps an earlier repository moves once that one is retired.',
                            { waiting: status.waiting })}
                    </Alert>}
                    {key && <EscrowLine status={status} canManage={canManage} onOpen={() => setDialog('escrow')} save={save} />}
                    <BackupKeyHostSection status={status} canManage={canManage} save={save} />
                    {canManage && <Stack direction="row" spacing={1}>
                        <Button variant="outlined" onClick={() => setDialog('key')}>
                            {key ? t('backups.tenantKey.change', 'Change key') : t('backups.tenantKey.set', 'Set a backup key')}
                        </Button>
                        {key && <Button color="warning" onClick={() => void save(retireTenantKey)}>
                            {t('backups.tenantKey.retire', 'Stop using it for new repositories')}
                        </Button>}
                    </Stack>}
                </Stack>
            </CardContent>
            <SetKeyDialog open={dialog === 'key'} onClose={() => setDialog('')} save={save} />
            <EscrowDialog open={dialog === 'escrow'} onClose={() => setDialog('')} save={save} status={status} />
        </Card>
    );
};

export default BackupTenantKeyCard;
