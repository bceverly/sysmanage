// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Inside the tenant key card: the KEY HOST, one of the tenant's own hosts
// that holds the secret key (installed there by the tenant, as root, never
// through SysManage), where restores, browsing, verification and drills of
// repositories on the tenant's key decrypt; and the hosts moved with
// copy-then-switch that can take the tenant's key in place, each a
// separate confirmed step followed by the rekey on the host's page.

import React, { useState } from 'react';
import {
    Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack,
    TextField, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
    checkKeyHost, clearKeyHost, setKeyHost, switchToTenantKey, SwitchOffer, TenantKeyStatus,
} from '../../Services/backupTenantKey';

type Save = (action: () => Promise<TenantKeyStatus>) => Promise<boolean>;

const KEY_DIR = '/etc/restate/tenant-key';

const reasonText = (t: TFunction, reason: string | null | undefined, fqdn: string): string => {
    const texts: Record<string, string> = {
        no_key_host: t('backups.keyHost.reasonNone', 'No key host is chosen: restores of backups on your key are by hand.'),
        offline: t('backups.keyHost.reasonOffline', 'The key host {{host}} is offline.', { host: fqdn }),
        not_checked: t('backups.keyHost.reasonNotChecked', 'The key host {{host}} has not reported its key yet.', { host: fqdn }),
        missing: t('backups.keyHost.reasonMissing', 'The key host {{host}} holds no usable secret key.', { host: fqdn }),
        unsafe: t('backups.keyHost.reasonUnsafe', 'A key file on {{host}} could be read or replaced by someone other than root.', { host: fqdn }),
        mismatch: t('backups.keyHost.reasonMismatch', 'The key on {{host}} is not your current backup key.', { host: fqdn }),
        restate: t('backups.keyHost.reasonRestate', 'restate on {{host}} cannot read through restate-proxy; upgrade it.', { host: fqdn }),
    };
    return texts[reason ?? ''] ?? '';
};

const switchReason = (t: TFunction, reason: string, version: string): string => {
    const texts: Record<string, string> = {
        key_not_post_quantum: t('backups.keyHost.switchNeedsPq', 'Needs a post-quantum backup key.'),
        not_encrypted: t('backups.keyHost.switchNotHeld', 'Not on a key the service holds: it moves to a new repository instead.'),
        restate_too_old_for_rewrap: t('backups.keyHost.switchRestateRewrap',
            'Sealed to a post-quantum key: needs restate {{version}} or later on this host, and restate and restate-proxy {{version}} or later on its storage host.',
            { version }),
        engine_too_old_for_rewrap: t('backups.keyHost.switchEngineRewrap', 'Sealed to a post-quantum key: needs a newer Professional+ backup engine.'),
        undo_journal_pending: t('backups.keyHost.switchJournal', 'An earlier move still keeps its undo journal: delete that journal first.'),
        moving: t('backups.keyHost.switchMoving', 'Its move is still under way.'),
        key_host: t('backups.keyHost.switchNeedsKeyHost', 'Needs a ready key host first, to read it back with your key.'),
    };
    return texts[reason] ?? t('backups.keyHost.switchLater', 'Cannot be switched in place yet.');
};

const SwitchDialog: React.FC<{ offer: SwitchOffer | null; onClose: () => void; save: Save }> = (
    { offer, onClose, save },
) => {
    const { t } = useTranslation();
    if (!offer) return null;
    const confirm = async () => {
        if (await save(() => switchToTenantKey(offer.host_id))) onClose();
    };
    return (
        <Dialog open onClose={onClose} maxWidth="sm" fullWidth>
            <DialogTitle>{t('backups.keyHost.switchTitle', 'Switch {{host}} to your key?', { host: offer.fqdn ?? offer.host_id })}</DialogTitle>
            <DialogContent>
                <Stack spacing={1.5}>
                    <Typography variant="body2">
                        {t('backups.keyHost.switchBody',
                            'New backups of this host are sealed to your key from its next backup. Its older backups stay on the keys the service holds until you move them: open the host, Encryption, preview the rekey and start it. The rekey is read back on your key host with your key alone; once you drop its undo journal, the keys the service held are retired.')}
                    </Typography>
                    {offer.rewrap && (
                        <Typography variant="body2">
                            {t('backups.keyHost.switchRewrapBody',
                                'This host\'s backups are sealed to a post-quantum key the service holds. The rekey reopens each file\'s header with that key and seals it to yours; the data is not rewritten. Its preview counts the files it rewraps. Afterwards the storage host confirms that only your key is named before you are asked to delete the undo journal.')}
                        </Typography>
                    )}
                    <Alert severity="info">
                        {t('backups.keyHost.switchOffsite',
                            'An off-site copy of this host keeps the older keys until it is brought across or copied again; the host\'s Encryption panel shows what each costs before you start it.')}
                    </Alert>
                </Stack>
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <Button variant="contained" onClick={() => void confirm()}>
                    {t('backups.keyHost.switchConfirm', 'Switch to my key')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

const SwitchOffers: React.FC<{ offers: SwitchOffer[]; canManage: boolean; save: Save }> = (
    { offers, canManage, save },
) => {
    const { t } = useTranslation();
    const [open, setOpen] = useState<SwitchOffer | null>(null);
    if (!offers.length) return null;
    return (
        <Stack spacing={1}>
            <Typography variant="subtitle2">{t('backups.keyHost.movedTitle', 'Moved hosts still on keys the service holds')}</Typography>
            {offers.map(offer => (
                <Stack key={offer.host_id} direction="row" spacing={2} sx={{ alignItems: 'center' }}>
                    <Typography variant="body2" sx={{ minWidth: 200 }}>{offer.fqdn ?? offer.host_id}</Typography>
                    {offer.reason
                        ? <Typography variant="body2" sx={{
                        color: "text.secondary"
                    }}>{switchReason(t, offer.reason, offer.rewrap_version ?? '')}</Typography>
                        : canManage && <Button size="small" variant="outlined" onClick={() => setOpen(offer)}>
                            {t('backups.keyHost.switchButton', 'Switch to my key')}
                        </Button>}
                </Stack>
            ))}
            <SwitchDialog offer={open} onClose={() => setOpen(null)} save={save} />
        </Stack>
    );
};

const BackupKeyHostSection: React.FC<{ status: TenantKeyStatus; canManage: boolean; save: Save }> = (
    { status, canManage, save },
) => {
    const { t } = useTranslation();
    const view = status.key_host;
    const [choice, setChoice] = useState('');
    if (!view || !status.key) return null;
    const fqdn = view.host?.fqdn ?? '';
    return (
        <Stack spacing={1.5}>
            <Typography variant="subtitle1">{t('backups.keyHost.title', 'Key host')}</Typography>
            <Typography variant="body2">
                {t('backups.keyHost.intro',
                    'Restores, browsing, verification and drills of backups on your key run on one of your own hosts that holds your secret key: the key host. Restores land in that host\'s staging directory. SysManage never sees the key: you install it there yourself, as root.')}
            </Typography>
            {view.host
                ? <Typography variant="body2">
                    {t('backups.keyHost.current', 'Key host: {{host}} ({{state}}), last checked {{when}}.',
                        { host: fqdn, state: view.host.online ? t('backups.keyHost.online', 'agent connected') : t('backups.keyHost.offline', 'agent not connected'),
                            when: view.checked_at ?? t('backups.keyHost.never', 'never') })}
                </Typography>
                : null}
            {view.ready
                ? <Alert severity="success">{t('backups.keyHost.ready', 'Ready: restores of backups on your key run on {{host}}.', { host: fqdn })}</Alert>
                : <Alert severity={view.host ? 'warning' : 'info'}>{reasonText(t, view.reason, fqdn)}</Alert>}
            {view.message && <Typography variant="body2" sx={{
                color: "text.secondary"
            }}>{view.message}</Typography>}
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                {t('backups.keyHost.install',
                    'On the key host, as root: create {{dir}} owned by root and writable by root alone, then copy in your secret key (mode 600) and its public half: name.sec and name.pub for a post-quantum key, name.secret.asc and name.public.asc for an OpenPGP key. Then check the key host again.',
                    { dir: KEY_DIR })}
            </Typography>
            {canManage && <Stack direction="row" spacing={1} sx={{
                alignItems: "center"
            }}>
                <TextField select size="small" sx={{ minWidth: 260 }} value={choice} onChange={e => setChoice(e.target.value)}
                    label={t('backups.keyHost.choose', 'Choose a key host')}>
                    {view.candidates.map(host => (
                        <MenuItem key={host.id} value={host.id}>{host.fqdn}</MenuItem>
                    ))}
                </TextField>
                <Button variant="outlined" disabled={!choice} onClick={() => void save(() => setKeyHost(choice))}>
                    {t('backups.keyHost.set', 'Use as key host')}
                </Button>
                {view.host && <Button onClick={() => void save(checkKeyHost)}>
                    {t('backups.keyHost.check', 'Check again')}
                </Button>}
                {view.host && <Button color="warning" onClick={() => void save(clearKeyHost)}>
                    {t('backups.keyHost.clear', 'No key host')}
                </Button>}
            </Stack>}
            <SwitchOffers offers={status.switch_offers ?? []} canManage={canManage} save={save} />
        </Stack>
    );
};

export default BackupKeyHostSection;
