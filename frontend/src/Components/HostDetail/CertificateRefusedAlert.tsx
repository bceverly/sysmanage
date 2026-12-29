// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { useTranslation } from 'react-i18next';
import { TFunction } from 'i18next';
import Alert from '@mui/material/Alert';
import AlertTitle from '@mui/material/AlertTitle';
import Typography from '@mui/material/Typography';

import type { SysManageHost } from '../../Services/hosts';
import { formatUTCTimestamp } from '../../utils/dateUtils';

/** certificate_refused_reason from the host API -> what happened and what to
 *  do, or null when the host is not being refused.  Literal t() calls, so the
 *  i18n checks can see every key. */
export function certificateRefusalMessage(t: TFunction, reason?: string | null): string | null {
    switch (reason) {
        case 'wrong_host':
            return t('hosts.certificateRefused.wrongHost', String.raw`Connections refused: this host presented a certificate issued to another host (deleted and registered again, or moved to a new machine). Agents 3.16.1.52 and later replace it automatically; older agents need client.crt and client.key in /etc/sysmanage-agent (C:\ProgramData\SysManage on Windows) moved aside and the agent restarted.`);
        case 'untrusted':
            return t('hosts.certificateRefused.untrusted', String.raw`Connections refused: this host presented a client certificate this server did not issue (for example, one from another SysManage server). Move client.crt and client.key in /etc/sysmanage-agent (C:\ProgramData\SysManage on Windows) aside and restart the agent; it then requests a new certificate.`);
        case 'revoked':
            return t('hosts.certificateRefused.revoked', "Connections refused: this host presented a certificate that has since been replaced by a newer one. Another machine may be running a copy of this agent (a clone or a restored backup). If this machine is the host, use Re-enroll Agent on the host's page.");
        case 'expired':
            return t('hosts.certificateRefused.expired', 'Connections refused: this host presented an expired client certificate, and certificates are enforced. The agent requests a new one automatically; if this persists, update the agent.');
        case 'required':
            return t('hosts.certificateRefused.required', 'Connections refused: certificates are enforced and this host presented none. Current agents request one automatically; if this persists, update the agent and check that nginx forwards client certificates.');
        default:
            return null;
    }
}

interface Props {
    host: SysManageHost | null;
}

/**
 * Shown on the host page while the server refuses this host's agent for its
 * client certificate.  Before this the host only showed as down, and the
 * reason was in the agent's own log (nextcloud, moved from a laptop to a VM,
 * 2026-12-27).
 */
const CertificateRefusedAlert: React.FC<Props> = ({ host }) => {
    const { t } = useTranslation();
    const message = certificateRefusalMessage(t, host?.certificate_refused_reason);
    if (!host || !message) {
        return null;
    }
    return (
        <Alert severity="error" sx={{ mb: 2 }} data-testid="certificate-refused">
            <AlertTitle>{t('hosts.certificateRefused.label', 'Connections refused')}</AlertTitle>
            <Typography variant="body2" sx={{ mb: 1 }}>{message}</Typography>
            <Typography variant="body2">
                {t('hosts.certificateRefused.since', 'Last recorded at {{time}} (refreshed at most hourly). This notice clears at the next accepted connection.', {
                    time: formatUTCTimestamp(host.certificate_refused_at),
                })}
            </Typography>
        </Alert>
    );
};

export default CertificateRefusedAlert;
