// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * "This host stops at a disk passphrase prompt when it restarts" (2026-12-01).
 * t14 (LUKS) was rebooted from the UI and stayed down until someone typed
 * its passphrase at the console.  The agent reports which hosts boot like
 * that; every reboot confirmation shows this before the reboot is sent.
 * Renders nothing when no host needs unlocking.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';
import Box from '@mui/material/Box';

export interface BootUnlockHost {
    id?: string | number;
    fqdn?: string;
    boot_unlock_required?: boolean | null;
    boot_unlock_method?: string | null;
}

export const needsUnlock = (hosts: BootUnlockHost[]): BootUnlockHost[] =>
    hosts.filter((h) => h.boot_unlock_required === true);

const methodLabel = (t: TFunction, method?: string | null): string => {
    switch (method) {
        case 'luks': return t('bootUnlock.method.luks', 'LUKS passphrase');
        case 'filevault': return t('bootUnlock.method.filevault', 'FileVault password');
        case 'bitlocker': return t('bootUnlock.method.bitlocker', 'BitLocker PIN or startup key');
        case 'geli': return t('bootUnlock.method.geli', 'GELI passphrase');
        case 'softraid_crypto': return t('bootUnlock.method.softraid', 'softraid passphrase');
        case 'cgd': return t('bootUnlock.method.cgd', 'cgd passphrase');
        default: return t('bootUnlock.method.other', 'disk passphrase');
    }
};

const BootUnlockNotice: React.FC<{ hosts: BootUnlockHost[] }> = ({ hosts }) => {
    const { t } = useTranslation();
    const locked = needsUnlock(hosts);
    if (locked.length === 0) return null;
    return (
        <Alert severity="warning" sx={{ mb: 2 }} data-testid="boot-unlock-notice">
            <AlertTitle>{t('bootUnlock.title', 'Someone must unlock the disk at the console')}</AlertTitle>
            {locked.length === 1 && hosts.length === 1 ? (
                <Box>
                    {t('bootUnlock.single', '{{hostname}} asks for its {{method}} when it starts, and stays down until someone types it at the console.', {
                        hostname: locked[0].fqdn,
                        method: methodLabel(t, locked[0].boot_unlock_method),
                    })}
                </Box>
            ) : (
                <>
                    <Box sx={{ mb: 0.5 }}>
                        {t('bootUnlock.many', 'These hosts ask for a passphrase when they start, and stay down until someone types it at the console:')}
                    </Box>
                    {locked.map((h) => (
                        <Box key={String(h.id ?? h.fqdn)}>
                            {h.fqdn}: {methodLabel(t, h.boot_unlock_method)}
                        </Box>
                    ))}
                </>
            )}
        </Alert>
    );
};

export default BootUnlockNotice;
