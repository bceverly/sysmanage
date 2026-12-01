// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Why a host needs a reboot, and whether it can wait (2026-12-01).  The
 * agent says why ("Kernel 7.0.0-44-generic is installed; 7.0.0-30-generic is
 * running", t14) but the UI showed only "Reboot required".  Livepatch, when
 * it is on, decides whether the reboot is urgent: with the running kernel
 * patched it can wait for the maintenance window.  Renders nothing while no
 * reboot is needed.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';

import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';
import Box from '@mui/material/Box';

export interface RebootHost {
    reboot_required?: boolean;
    reboot_required_reason?: string | null;
    livepatch?: { patch_state?: string | null; check_state?: string | null } | null;
}

// canonical-livepatch's states that mean the running kernel is covered.
const PATCHED = new Set(['applied', 'nothing-to-apply']);

const RebootRequiredNotice: React.FC<{ host?: RebootHost | null }> = ({ host }) => {
    const { t } = useTranslation();
    if (!host?.reboot_required) return null;
    const state = host.livepatch?.patch_state ?? null;
    const patched = state !== null && PATCHED.has(state);
    return (
        <Alert severity={patched ? 'info' : 'warning'} sx={{ mb: 2 }} data-testid="reboot-required-notice">
            <AlertTitle>{t('hosts.rebootRequired', 'Reboot required')}</AlertTitle>
            {host.reboot_required_reason && <Box>{host.reboot_required_reason}</Box>}
            {host.livepatch && (
                <Box sx={{ mt: 0.5 }}>
                    {patched
                        ? t('rebootNotice.livepatchPatched', 'Livepatch is keeping the running kernel patched, so the reboot can wait for its maintenance window.')
                        : t('rebootNotice.livepatchNotPatched', 'Livepatch is on but has not patched the running kernel ({{state}}): reboot soon.', {
                            state: state ?? t('rebootNotice.unknownState', 'state unknown'),
                        })}
                </Box>
            )}
        </Alert>
    );
};

export default RebootRequiredNotice;
