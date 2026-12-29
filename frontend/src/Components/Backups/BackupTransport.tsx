// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// How hosts reach the backup storage (ROADMAP 25.5): restate-proxy on the
// storage host over HTTPS, the only transport since 28.10.  A target still on
// NFS is sent nothing and shown as an error, with the switch to restate-proxy
// (the repositories stay where they are).  Each host makes its own token for
// the proxy; the server only ever sees its hash.

import React, { useEffect, useState } from 'react';
import {
    Alert,
    Button,
    Checkbox,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormControlLabel,
    Stack,
    TextField,
    Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import AsyncButton from '../AsyncButton';
import { setTransport } from '../../Services/backups';
import type { BackupTarget, TransportInput } from '../../Services/backups';
import { apiDetail } from './backupLabels';

const toInput = (target: BackupTarget): TransportInput => ({
    transport: 'proxy',
    // Switching from NFS: restate-proxy runs on the storage host.
    proxy_host: target.transport?.proxy_host ?? target.storage_hostname ?? '',
    proxy_port: target.transport?.proxy_port ?? 8443,
    proxy_pin_sha256: target.transport?.proxy_pin_sha256 ?? '',
    proxy_ca_pem: '',
    remove_proxy_ca: false,
});

export const TransportDialog: React.FC<{
    open: boolean;
    target: BackupTarget;
    onClose: () => void;
    onSaved: () => void;
}> = ({ open, target, onClose, onSaved }) => {
    const { t } = useTranslation();
    const [form, setForm] = useState<TransportInput>(toInput(target));
    const [error, setError] = useState<string | null>(null);
    useEffect(() => {
        if (open) {
            setForm(toInput(target));
            setError(null);
        }
    }, [open, target]);
    const set = (patch: Partial<TransportInput>) => setForm(f => ({ ...f, ...patch }));
    const savedCa = Boolean(target.transport?.proxy_ca);
    const save = async () => {
        setError(null);
        try {
            await setTransport(target.id, {
                transport: 'proxy',
                proxy_host: form.proxy_host,
                proxy_port: form.proxy_port,
                proxy_pin_sha256: form.proxy_pin_sha256 || null,
                proxy_ca_pem: form.proxy_ca_pem || null,
                remove_proxy_ca: Boolean(form.remove_proxy_ca),
            });
            onSaved();
            onClose();
        } catch (err) {
            setError(apiDetail(err, t('backups.transport.saveError', 'How hosts reach the storage could not be saved.')));
        }
    };
    return (
        <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
            <DialogTitle>{t('backups.transport.title', 'How hosts reach the storage')}</DialogTitle>
            <DialogContent>
                <Stack spacing={2} sx={{ mt: 1 }}>
                    {error && <Alert severity="error">{error}</Alert>}
                    <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                        {t('backups.transport.proxyIntroOnly',
                            'Run restate-proxy on the storage host. Each host makes its own token for it, which never leaves the host, and the storage host writes the grants. Backups, restores, browsing and comparisons all go through the proxy.')}
                    </Typography>
                    <TextField label={t('backups.transport.host', 'Proxy address hosts reach')} value={form.proxy_host ?? ''}
                        onChange={e => set({ proxy_host: e.target.value })}
                        helperText={t('backups.transport.hostHelp',
                            'The name or address in the proxy\'s certificate, as hosts resolve it.')} />
                    <TextField type="number" label={t('backups.transport.port', 'Port')} value={form.proxy_port ?? ''}
                        slotProps={{ htmlInput: { min: 1, max: 65535 } }}
                        onChange={e => set({ proxy_port: e.target.value === '' ? null : Number(e.target.value) })} />
                    <TextField label={t('backups.transport.pin', 'Pinned key (SHA-256, optional)')}
                        value={form.proxy_pin_sha256 ?? ''}
                        onChange={e => set({ proxy_pin_sha256: e.target.value.trim() })}
                        helperText={t('backups.transport.pinHelp',
                            'Hosts then accept only a proxy certificate with this public key.')} />
                    <TextField label={t('backups.transport.ca', 'Site CA certificate (PEM, optional)')} multiline minRows={3}
                        value={form.proxy_ca_pem ?? ''}
                        onChange={e => set({ proxy_ca_pem: e.target.value })}
                        helperText={savedCa
                            ? t('backups.transport.caKept', 'A CA is saved. Paste another to replace it; left empty, the saved one is kept.')
                            : t('backups.transport.caHelp', 'For a proxy certificate your own CA signed. Hosts trust it for their backups only.')} />
                    {savedCa && !form.proxy_ca_pem && (
                        <FormControlLabel
                            control={<Checkbox checked={Boolean(form.remove_proxy_ca)}
                                onChange={e => set({ remove_proxy_ca: e.target.checked })} />}
                            label={t('backups.transport.caRemove', 'Remove the saved CA and trust the system store')} />
                    )}
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <AsyncButton variant="contained" onClick={save}
                    disabled={!(form.proxy_host ?? '').trim()}>
                    {t('common.save', 'Save')}
                </AsyncButton>
            </DialogActions>
        </Dialog>
    );
};

const BackupTransport: React.FC<{
    target: BackupTarget;
    canManage: boolean;
    onChanged: () => void;
    /** false: the card puts the Change button in its own header. */
    inline?: boolean;
}> = ({ target, canManage, onChanged, inline = true }) => {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    const proxy = target.transport?.transport === 'proxy';
    const retired = target.transport?.transport === 'nfs';
    const pending = proxy && Boolean(target.transport?.pending);
    const certificate = target.transport?.certificate;
    const via = () => {
        if (retired) {
            // Left on NFS (28.10): sent nothing until it is switched.
            return (
                <Typography component="span" variant="body2" color="error">
                    {t('backups.transport.viaNfsRetired', 'NFS (no longer supported)')}
                </Typography>
            );
        }
        if (pending) {
            return t('backups.transport.viaProxyPending',
                'restate-proxy (not set up yet: choose the storage host that runs restate-proxy)');
        }
        return <>{t('backups.transport.viaProxy', 'restate-proxy at')} <code>{target.transport?.url ?? ''}</code></>;
    };
    return (
        <Typography variant="body2" component="div">
            {t('backups.transport.title', 'How hosts reach the storage')}:{' '}
            {via()}
            {proxy && !pending && !target.transport?.proxy_ca && (
                <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block' }}>
                    {certificate
                        ? t('backups.transport.certIssued',
                            'Certificate from the SysManage CA, valid until {{date}}',
                            { date: new Date(certificate.expires).toLocaleDateString() })
                        : t('backups.transport.certWaiting',
                            'Waiting for the storage host to ask for its certificate')}
                </Typography>
            )}
            {canManage && inline && (
                <Button size="small" sx={{ ml: 1 }} onClick={() => setOpen(true)} color={retired ? 'error' : 'primary'}>
                    {retired
                        ? t('backups.transport.switchToProxy', 'Switch to restate-proxy')
                        : t('backups.transport.change', 'Change')}
                </Button>
            )}
            {inline && (
                <TransportDialog open={open} target={target} onClose={() => setOpen(false)} onSaved={onChanged} />
            )}
        </Typography>
    );
};

export default BackupTransport;
