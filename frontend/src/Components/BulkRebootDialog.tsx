// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Confirms "Reboot Selected" (2026-12-01).  It used to send every reboot the
 * moment it was clicked -- t14 and t480 together -- with no chance to see
 * that t14 would stop at its LUKS passphrase prompt.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';

import Button from '@mui/material/Button';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogTitle from '@mui/material/DialogTitle';
import Typography from '@mui/material/Typography';

import BootUnlockNotice, { BootUnlockHost, needsUnlock } from './BootUnlockNotice';

interface Props {
    open: boolean;
    hosts: BootUnlockHost[];
    onCancel: () => void;
    onConfirm: () => void;
}

const BulkRebootDialog: React.FC<Props> = ({ open, hosts, onCancel, onConfirm }) => {
    const { t } = useTranslation();
    const locked = needsUnlock(hosts).length > 0;
    return (
        <Dialog open={open} onClose={onCancel} maxWidth="sm" fullWidth aria-labelledby="bulk-reboot-title">
            <DialogTitle id="bulk-reboot-title">
                {t('hosts.confirmReboot', 'Confirm System Reboot')}
            </DialogTitle>
            <DialogContent>
                <BootUnlockNotice hosts={hosts} />
                <Typography>
                    {t('hosts.confirmRebootSelected', 'Reboot {{n}} host(s)? Each is unavailable for a few minutes.', {
                        n: hosts.length,
                    })}
                </Typography>
            </DialogContent>
            <DialogActions>
                <Button onClick={onCancel}>{t('common.cancel', 'Cancel')}</Button>
                <Button onClick={onConfirm} color="warning" variant="contained">
                    {locked
                        ? t('hosts.rebootOrchestration.rebootAnywayButton', 'Reboot Anyway')
                        : t('hosts.reboot', 'Reboot')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

export default BulkRebootDialog;
