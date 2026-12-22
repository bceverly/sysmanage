// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * A reboot the agent holds until a backup job finishes (2026-12-20).  An
 * update's reboot threw away eight hours of macbookair's full-read
 * verification (production, 2026-12-19); the agent now lets the job finish
 * first.  So a reboot that has not happened yet never looks broken, the host
 * page says what it waits for and how far that job has got, and offers
 * "Reboot now anyway" (the job is stopped by the shutdown and runs again
 * after the restart).  Polled; renders nothing while nothing waits.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';
import Button from '@mui/material/Button';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogContentText from '@mui/material/DialogContentText';
import DialogTitle from '@mui/material/DialogTitle';

import { doGetRebootDeferral, doRebootHost, type RebootDeferral } from '../../Services/hosts';
import { hasPermissionSync, SecurityRoles } from '../../Services/permissions';
import { deferralText, jobName } from './rebootDeferral';
import { formatUTCTimestamp } from '../../utils/dateUtils';
import { apiErrorText } from '../../utils/apiErrorText';

const POLL_MS = 30000;

interface Props {
    hostId: string;
    initial?: RebootDeferral | null;
}

const RebootDeferredNotice: React.FC<Props> = ({ hostId, initial = null }) => {
    const { t } = useTranslation();
    const [deferral, setDeferral] = useState<RebootDeferral | null>(initial);
    const [confirmOpen, setConfirmOpen] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [sent, setSent] = useState(false);

    const refresh = useCallback(async () => {
        if (!hostId) return;
        try {
            setDeferral(await doGetRebootDeferral(hostId));
        } catch {
            // No banner rather than a wrong one.
        }
    }, [hostId]);

    useEffect(() => {
        void refresh();
        const timer = setInterval(() => { void refresh(); }, POLL_MS);
        return () => clearInterval(timer);
    }, [refresh]);

    if (!deferral) return null;

    const rebootNow = async () => {
        setConfirmOpen(false);
        setError(null);
        try {
            await doRebootHost(hostId, true);
            setSent(true);
        } catch (rebootError) {
            setError(apiErrorText(rebootError, t('hosts.rebootFailed', 'Failed to request reboot')));
        }
    };

    const canReboot = hasPermissionSync(SecurityRoles.REBOOT_HOST);
    const action = canReboot && !sent ? (
        <Button color="inherit" size="small" onClick={() => setConfirmOpen(true)} data-testid="reboot-now-anyway">
            {t('rebootDeferred.rebootNow', 'Reboot now anyway')}
        </Button>
    ) : undefined;

    return (
        <>
            <Alert severity="info" sx={{ mb: 2 }} action={action} data-testid="reboot-deferred-notice">
                <AlertTitle>{t('rebootDeferred.title', 'Reboot deferred')}</AlertTitle>
                {deferralText(t, deferral)}
                {deferral.deadline && (
                    <div>
                        {t('rebootDeferred.deadline', 'If the job is still running at {{time}}, the reboot goes ahead.', {
                            time: formatUTCTimestamp(deferral.deadline),
                        })}
                    </div>
                )}
                {sent && <div>{t('rebootDeferred.sent', 'Reboot requested without waiting.')}</div>}
                {error && <div>{error}</div>}
            </Alert>
            <Dialog open={confirmOpen} onClose={() => setConfirmOpen(false)}>
                <DialogTitle>{t('rebootDeferred.confirmTitle', 'Reboot now?')}</DialogTitle>
                <DialogContent>
                    <DialogContentText>
                        {t('rebootDeferred.confirmText', 'The reboot stops the running backup job ({{job}}). It runs again about 30 minutes after the host is back.', {
                            job: jobName(t, deferral),
                        })}
                    </DialogContentText>
                </DialogContent>
                <DialogActions>
                    <Button onClick={() => setConfirmOpen(false)}>{t('common.cancel', 'Cancel')}</Button>
                    <Button color="warning" variant="contained" onClick={() => { void rebootNow(); }} data-testid="reboot-now-confirm">
                        {t('rebootDeferred.rebootNow', 'Reboot now anyway')}
                    </Button>
                </DialogActions>
            </Dialog>
        </>
    );
};

export default RebootDeferredNotice;
