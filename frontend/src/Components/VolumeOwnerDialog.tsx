// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Set, replace or remove a Mac's volume owner password (2026-12-20).  An
// Apple Silicon Mac installs macOS updates and upgrades only with it.  The
// password goes to the server once and is never shown again: the dialog only
// ever sees whether one is set, for which account, by whom and when.

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
    Alert,
    Box,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    TextField,
    Typography,
} from '@mui/material';

import { SecurityRoles } from '../Services/permissions';
import { usePermission } from '../Services/usePermission';
import { VolumeOwnerStatus, volumeOwnerService } from '../Services/volumeOwner';
import { apiErrorText } from '../utils/apiErrorText';
import { formatUTCTimestamp } from '../utils/dateUtils';

/** Why the password could not be sent to the host now, in words. */
export const volumeOwnerKeyProblem = (t: TFunction, code?: string | null): string | null => {
    if (!code) return null;
    if (code === 'host_certificate_expired') {
        return t(
            'volumeOwner.keyExpired',
            "This Mac's client certificate has expired, so the password cannot be sent to it until the agent renews it.",
        );
    }
    return t(
        'volumeOwner.noKey',
        'This Mac has no client certificate from its agent yet, so the password cannot be sent to it. Update the agent and let it request its certificate.',
    );
};

/** "Set by X on DATE for account Y", or null when nothing is set. */
export const volumeOwnerSetLine = (t: TFunction, status?: VolumeOwnerStatus | null): string | null => {
    if (!status?.set) return null;
    return t('volumeOwner.setBy', 'Set by {{who}} on {{when}} for the account {{account}}.', {
        who: status.set_by || t('volumeOwner.unknownUser', 'an unknown user'),
        when: formatUTCTimestamp(status.set_at),
        account: status.username,
    });
};

interface VolumeOwnerDialogProps {
    open: boolean;
    hostId: string;
    hostName: string;
    status: VolumeOwnerStatus | null;
    onClose: () => void;
    onChanged: (status: VolumeOwnerStatus) => void;
}

const VolumeOwnerDialog: React.FC<VolumeOwnerDialogProps> = ({ open, hostId, hostName, status, onClose, onChanged }) => {
    const { t } = useTranslation();
    const canManage = usePermission(SecurityRoles.MANAGE_VOLUME_OWNER_PASSWORDS);
    const [username, setUsername] = useState('');
    const [password, setPassword] = useState('');
    const [editing, setEditing] = useState(false);
    const [confirmRemove, setConfirmRemove] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        // Nothing typed outlives the dialog.
        setPassword('');
        setUsername(status?.username || '');
        setEditing(!status?.set);
        setConfirmRemove(false);
        setError(null);
    }, [open, status]);

    const close = () => {
        setPassword('');
        onClose();
    };

    const save = async () => {
        setBusy(true);
        setError(null);
        try {
            const next = await volumeOwnerService.set(hostId, username.trim(), password);
            setPassword('');
            onChanged(next);
            onClose();
        } catch (saveError) {
            setError(apiErrorText(saveError, t('volumeOwner.saveFailed', 'The password could not be saved.')));
        } finally {
            setBusy(false);
        }
    };

    const remove = async () => {
        setBusy(true);
        setError(null);
        try {
            const next = await volumeOwnerService.clear(hostId);
            onChanged(next);
            onClose();
        } catch (removeError) {
            setError(apiErrorText(removeError, t('volumeOwner.removeFailed', 'The password could not be removed.')));
        } finally {
            setBusy(false);
        }
    };

    const setLine = volumeOwnerSetLine(t, status);
    const keyProblem = volumeOwnerKeyProblem(t, status?.key_problem);
    const canSave = canManage && editing && username.trim() !== '' && password !== '' && !busy;

    return (
        <Dialog open={open} onClose={close} maxWidth="sm" fullWidth>
            <DialogTitle>{t('volumeOwner.title', 'Volume owner password for {{host}}', { host: hostName })}</DialogTitle>
            <DialogContent>
                <Typography variant="body2" sx={{ mb: 1 }}>
                    {t(
                        'volumeOwner.why',
                        'An Apple Silicon Mac installs macOS updates and upgrades only with the password of a volume owner: an account allowed to unlock its startup disk, usually the administrator account made when the Mac was set up.',
                    )}
                </Typography>
                <Typography variant="body2" sx={{ mb: 2 }}>
                    {t(
                        'volumeOwner.how',
                        "SysManage keeps the password in its vault (OpenBAO), never in its database. It is sent only inside the signed command that installs a macOS update, encrypted to this Mac's own key, and handed to the installer on its input. It is never written to the Mac's disk, logged, or shown again here.",
                    )}
                </Typography>
                {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                {keyProblem && status?.set && <Alert severity="warning" sx={{ mb: 2 }}>{keyProblem}</Alert>}
                {setLine && <Alert severity="success" sx={{ mb: 2 }}>{setLine}</Alert>}
                {!canManage && (
                    <Alert severity="info" sx={{ mb: 2 }}>
                        {t('volumeOwner.noRole', 'Changing it needs the Manage Volume Owner Passwords role.')}
                    </Alert>
                )}
                {confirmRemove && (
                    <Alert severity="warning" sx={{ mb: 2 }}>
                        {t(
                            'volumeOwner.confirmRemove',
                            'Remove the password from the vault? macOS updates and upgrades on this Mac will need it again.',
                        )}
                    </Alert>
                )}
                {canManage && editing && (
                    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, mt: 1 }}>
                        <TextField
                            label={t('volumeOwner.username', 'Account name of a volume owner')}
                            helperText={t('volumeOwner.usernameHelp', 'The short account name, for example the administrator account')}
                            value={username}
                            onChange={(event) => setUsername(event.target.value)}
                            autoComplete="off"
                            size="small"
                        />
                        <TextField
                            label={t('volumeOwner.password', 'Password')}
                            type="password"
                            value={password}
                            onChange={(event) => setPassword(event.target.value)}
                            autoComplete="new-password"
                            size="small"
                        />
                    </Box>
                )}
            </DialogContent>
            <DialogActions>
                {canManage && status?.set && !confirmRemove && (
                    <Button color="error" onClick={() => setConfirmRemove(true)} disabled={busy}>
                        {t('volumeOwner.remove', 'Remove')}
                    </Button>
                )}
                {confirmRemove && (
                    <Button color="error" variant="contained" onClick={() => void remove()} disabled={busy}>
                        {t('volumeOwner.removeConfirmed', 'Remove the password')}
                    </Button>
                )}
                {canManage && status?.set && !editing && (
                    <Button onClick={() => setEditing(true)} disabled={busy}>
                        {t('volumeOwner.replace', 'Replace')}
                    </Button>
                )}
                <Button onClick={close}>{t('common.cancel', 'Cancel')}</Button>
                {canManage && editing && (
                    <Button variant="contained" onClick={() => void save()} disabled={!canSave}>
                        {t('volumeOwner.save', 'Save')}
                    </Button>
                )}
            </DialogActions>
        </Dialog>
    );
};

export default VolumeOwnerDialog;
