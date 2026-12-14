// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The storage host's append-only audit (ROADMAP 24.1 / 24.5), as warnings on
// the target: what is wrong, which hosts it touches, and what to change.  The
// storage host's agent checks; it changes nothing.

import type { AlertColor } from '@mui/material';
import type { TFunction } from 'i18next';
import type { BackupHost, BackupTarget } from '../../Services/backups';

const finding = (target: BackupTarget, code: string) => target.storage_audit?.[code.replace(/^audit_/, '')];

export const auditSeverity = (target: BackupTarget, code: string): AlertColor =>
    finding(target, code)?.level === 'error' ? 'error' : 'warning';

const hostNames = (target: BackupTarget, hosts: BackupHost[], code: string): string => {
    const names = new Map(hosts.map(h => [h.host_id, h.fqdn]));
    return (finding(target, code)?.hosts ?? []).map(id => names.get(id) ?? id).join(', ');
};

export const auditText = (t: TFunction, target: BackupTarget, hosts: BackupHost[], code: string): string => {
    const entry = finding(target, code);
    const params = entry?.params ?? {};
    const who = hostNames(target, hosts, code);
    switch (code) {
        case 'audit_service_account':
            return t('backups.audit.serviceAccount', 'The backup service account {{account}} does not exist on the storage host.',
                { account: typeof params.account === 'string' ? params.account : (target.service_account ?? '') });
        case 'audit_own_filesystem':
            return t('backups.audit.ownFilesystemOnly',
                'Not on their own filesystem: {{hosts}}. Give each host its own ZFS dataset or btrfs subvolume.',
                { hosts: who });
        case 'audit_repository_made':
            return t('backups.audit.repositoryMade',
                'No repository on the storage host yet: {{hosts}}. Prepare storage, on each host\'s Backups tab, makes it; until then restate-proxy refuses their backups.',
                { hosts: who });
        case 'audit_append_only_layout':
            return t('backups.audit.appendOnly',
                'Not append-only: {{hosts}} could delete or overwrite their own finished backups. The protect step after the next backup locks them (restate 2.1.0.1 or later; 2.1.0.3 on FreeBSD with ZFS).',
                { hosts: who });
        case 'audit_proxy_running':
            return params.problem === 'not_installed'
                ? t('backups.audit.proxyMissing', 'restate-proxy is not installed on the storage host, so hosts cannot reach their backups through it.')
                : t('backups.audit.proxyStopped', 'restate-proxy is not running on the storage host, so hosts cannot reach their backups through it.');
        case 'audit_proxy_certificate':
            switch (params.problem) {
                case 'expired':
                    return t('backups.audit.proxyCertExpired', 'The restate-proxy certificate has expired. Hosts refuse the proxy until it is renewed.');
                case 'expiring':
                    return t('backups.audit.proxyCertExpiring', 'The restate-proxy certificate expires in {{days}} days. Renew it before then.',
                        { days: typeof params.days === 'number' ? params.days : '?' });
                case 'unreadable':
                    return t('backups.audit.proxyCertUnreadable', 'The restate-proxy certificate on the storage host is not a certificate the agent can read.');
                default:
                    return t('backups.audit.proxyCertMissing', 'The storage host has no restate-proxy certificate at /etc/restate/proxy.crt.');
            }
        case 'audit_proxy_grants':
            return t('backups.audit.proxyGrants',
                'restate-proxy does not accept the grant for: {{hosts}}. Run restate-proxy --check-grants on the storage host to see why.',
                { hosts: who });
        default:
            return t('backups.audit.other', 'Storage check: {{code}}', { code: code.replace(/^audit_/, '') });
    }
};
