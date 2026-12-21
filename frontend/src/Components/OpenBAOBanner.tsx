// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// OpenBAO, the secret store, needs attention (ROADMAP 28.5; Bryan,
// 2026-12-21).  More and more depends on it -- stored secrets, automation
// script secrets, a Mac's volume owner password, Ubuntu Pro keys, backup
// keys -- and an outage used to show only on the OpenBAO card in Settings >
// Integrations.  Every page now says so, to the users who can do something
// about it (Start Vault or Stop Vault; nobody else polls):
//
// * unreachable or sealed: an error naming what cannot be used until it is
//   back, built from the server's list (GET /openbao/health ``affected``);
// * secret deletes waiting for OpenBAO, alone: a warning;
// * nothing when OpenBAO is not configured, or all is well.
//
// Polled once a minute while the page is visible, backing off (doubling, at
// most 15 minutes) while the server does not answer, never more often.  It
// clears itself on recovery and has no close button: a safety warning stays
// on while the problem lasts.  The server answers for the active tenant.

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useNavigate } from 'react-router';
import { Alert, AlertTitle, Box, Button } from '@mui/material';
import { openBAOService, OpenBAOHealthSummary } from '../Services/openBAOService';
import { hasPermission, SecurityRoles } from '../Services/permissions';
import { useVisiblePolling } from '../hooks/useVisiblePolling';

export const OPENBAO_SETTING = '/settings#integrations';
export const POLL_MS = 60000;
export const MAX_BACKOFF_MS = 15 * 60000;
const HEIGHT_VAR = '--openbao-banner-height';

/** May this user manage OpenBAO?  False on any error. */
export async function mayManageOpenBAO(): Promise<boolean> {
    try {
        const [start, stop] = await Promise.all([
            hasPermission(SecurityRoles.START_VAULT),
            hasPermission(SecurityRoles.STOP_VAULT),
        ]);
        return start || stop;
    } catch {
        return false;
    }
}

/** The next poll delay after an error: doubled, at most MAX_BACKOFF_MS. */
export function backoff(delay: number): number {
    return Math.min(Math.max(delay, POLL_MS) * 2, MAX_BACKOFF_MS);
}

/** The features the server says need OpenBAO, named in the user's language. */
export function affectedText(t: TFunction, codes: string[], language?: string): string {
    const names: Record<string, string> = {
        stored_secrets: t('openbaoBanner.feature.storedSecrets', 'stored SSH keys and certificates'),
        automation_secrets: t('openbaoBanner.feature.automationSecrets', 'automation script secrets'),
        volume_owner_passwords: t('openbaoBanner.feature.volumeOwnerPasswords', 'Mac volume owner passwords for macOS updates'),
        ubuntu_pro_keys: t('openbaoBanner.feature.ubuntuProKeys', 'Ubuntu Pro keys waiting for approval'),
        backup_keys: t('openbaoBanner.feature.backupKeys', 'backup encryption keys and off-site copy credentials'),
        cloud_backup_passwords: t('openbaoBanner.feature.cloudBackupPasswords', 'Apple ID passwords for iCloud backups'),
        dynamic_secrets: t('openbaoBanner.feature.dynamicSecrets', 'dynamic secret leases'),
        integration_credentials: t('openbaoBanner.feature.integrationCredentials', 'integration and identity provider credentials'),
    };
    const items = Array.from(new Set(codes))
        .filter((code) => Object.hasOwn(names, code))
        .map((code) => names[code]); // nosemgrep: detect-object-injection
    try {
        return new Intl.ListFormat(language, { style: 'long', type: 'conjunction' }).format(items);
    } catch {
        return items.join(', ');
    }
}

/** Is there anything to show? */
export function needsBanner(health: OpenBAOHealthSummary | null): boolean {
    return !!health && health.configured && !!health.problem;
}

const OpenBAOBanner: React.FC = () => {
    const { t, i18n } = useTranslation();
    const navigate = useNavigate();
    const [health, setHealth] = useState<OpenBAOHealthSummary | null>(null);
    const [delay, setDelay] = useState(POLL_MS);
    const ref = useRef<HTMLDivElement>(null);

    const check = useCallback(async () => {
        if (!localStorage.getItem('bearer_token') || !(await mayManageOpenBAO())) {
            setHealth(null);
            return;
        }
        try {
            setHealth(await openBAOService.getHealth());
            setDelay(POLL_MS);
        } catch {
            // The server did not answer (or is older): show nothing, ask less often.
            setHealth(null);
            setDelay((current) => backoff(current));
        }
    }, []);

    useEffect(() => {
        void check();
    }, [check]);
    useVisiblePolling(check, delay);

    const visible = needsBanner(health);

    useEffect(() => {
        const root = document.documentElement;
        const clear = () => root.style.setProperty(HEIGHT_VAR, '0px');
        if (!visible || !ref.current) {
            clear();
            return clear;
        }
        root.style.setProperty(HEIGHT_VAR, `${ref.current.offsetHeight}px`);
        return clear;
    }, [visible, health]);

    if (!visible || !health) return null;
    const pending = health.pending_secret_deletes ?? 0;
    const pendingText = t(
        'openbaoBanner.pendingDeletes',
        '{{count}} secrets are waiting to be deleted from OpenBAO; they will be removed automatically when it accepts.',
        { count: pending },
    );
    const outage = health.problem === 'unreachable' || health.problem === 'sealed';
    const features = affectedText(t, health.affected ?? [], i18n?.language);
    const open = (
        <Button color="inherit" variant="outlined" size="small" sx={{ whiteSpace: 'nowrap' }}
            onClick={() => navigate(OPENBAO_SETTING)}>
            {t('openbaoBanner.open', 'OpenBAO settings')}
        </Button>
    );
    return (
        <Box
            ref={ref}
            data-testid="openbao-banner"
            data-problem={health.problem}
            sx={{
                position: 'fixed',
                top: 'calc(var(--security-banner-height, 0px) + var(--navbar-height, 7rem) + var(--migration-banner-height, 0px) + var(--threat-model-banner-height, 0px) + var(--post-quantum-banner-height, 0px) + var(--server-certificate-banner-height, 0px))',
                left: 0,
                right: 0,
                zIndex: 995,
            }}
        >
            <Alert severity={outage ? 'error' : 'warning'} variant="filled" sx={{ borderRadius: 0 }} action={open}>
                {health.problem === 'unreachable' && (
                    <AlertTitle>{t('openbaoBanner.unreachableTitle', 'OpenBAO, the secret store, cannot be reached')}</AlertTitle>
                )}
                {health.problem === 'sealed' && (
                    <AlertTitle>{t('openbaoBanner.sealedTitle', 'OpenBAO, the secret store, is sealed')}</AlertTitle>
                )}
                {outage && features && (
                    <Box component="span" sx={{ display: 'block' }}>
                        {t('openbaoBanner.affected', 'Until it is back, SysManage cannot read or store {{features}}.', { features })}
                    </Box>
                )}
                {pending > 0 && (
                    <Box component="span" sx={{ display: 'block' }}>{pendingText}</Box>
                )}
            </Alert>
        </Box>
    );
};

export default OpenBAOBanner;
