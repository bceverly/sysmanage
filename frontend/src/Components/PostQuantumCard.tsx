// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Post-quantum key exchange (28.18): refuse classical connections.  An admin
// cannot lock themselves out: the button needs this browser's own connection
// to be post-quantum (nginx refuses the change otherwise), a host that has
// connected post-quantum, and confirmation while hosts are not ready -- who
// are then listed, because once refused they look merely "down".

import React, { useCallback, useEffect, useState } from 'react';
import {
    Alert, Box, Button, Card, CardContent, Divider, List, ListItem, ListItemText, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { keyExchangeStatus } from './hostsColumns';
import {
    PostQuantumHost, PostQuantumView, isPostQuantumGroup, postQuantumService,
} from '../Services/postQuantum';

interface ApiError {
    response?: { status?: number; data?: { detail?: { code?: string; message?: string } | string } | string };
}

const PostQuantumCard: React.FC = () => {
    const { t } = useTranslation();
    const [data, setData] = useState<PostQuantumView | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [confirm, setConfirm] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);

    const load = useCallback(async () => {
        try {
            const view = await postQuantumService.get();
            if (!view?.status?.hosts) throw new Error('unexpected response');
            setData(view);
            setError(null);
        } catch {
            setError(t('postQuantum.card.loadError', 'Could not load the post-quantum settings.'));
        }
    }, [t]);

    useEffect(() => { void load(); }, [load]);

    const failed = (err: unknown) => {
        const response = (err as ApiError)?.response;
        const detail = typeof response?.data === 'object' ? response?.data?.detail : undefined;
        if (response?.status === 426) {
            return t('postQuantum.card.browserRefused', 'Your browser connected with classical key exchange, so this server will not take the change from it. Use a current browser.');
        }
        if (typeof detail === 'object' && detail?.message) return detail.message;
        return t('postQuantum.card.saveError', 'Could not change the setting.');
    };

    const change = async (action: () => Promise<PostQuantumView>) => {
        setSaving(true);
        setError(null);
        try {
            const view = await action();
            if (!view?.status?.hosts) throw new Error('unexpected response');
            setData(view);
            setConfirm(null);
        } catch (err) {
            const detail = (err as ApiError)?.response?.data;
            const code = typeof detail === 'object' && typeof detail?.detail === 'object' ? detail.detail.code : undefined;
            if (code === 'hosts_not_ready') setConfirm(failed(err));
            else setError(failed(err));
        } finally {
            setSaving(false);
        }
    };

    if (!data) {
        return error ? <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert> : null;
    }
    const { status, browserGroup } = data;
    const hosts = status.hosts;
    const browserPq = isPostQuantumGroup(browserGroup);
    const canRequire = status.can_change && browserPq && hosts.post_quantum > 0
        && status.server_capable !== false && !status.server_fips;

    const hostList = (rows: PostQuantumHost[]) => (
        <List dense data-testid="post-quantum-hosts">
            {rows.map((row) => (
                <ListItem key={`${row.tenant_id ?? ''}${row.id}`} disableGutters>
                    <ListItemText
                        primary={row.fqdn ?? row.id}
                        secondary={[
                            keyExchangeStatus(t, row.tls_status)?.label,
                            row.fips ? t('postQuantum.card.fipsHost', 'FIPS mode') : null,
                            row.tls_group,
                            row.tls_library,
                        ].filter(Boolean).join(', ')}
                    />
                </ListItem>
            ))}
        </List>
    );

    let browserText = t('postQuantum.card.browserUnknown', 'not reported (there is no nginx in front of this server)');
    if (browserGroup) {
        browserText = browserPq
            ? t('postQuantum.card.browserPq', 'post-quantum ({{group}})', { group: browserGroup })
            : t('postQuantum.card.browserClassical', 'classical ({{group}}): use a current browser to change this setting', { group: browserGroup });
    }

    return (
        <Card variant="outlined" sx={{ mb: 2 }} data-testid="post-quantum-card">
            <CardContent>
                <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                    {t('postQuantum.card.title', 'Post-quantum key exchange')}
                </Typography>
                <Divider sx={{ my: 1.5 }} />
                <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
                    {t('postQuantum.card.intro', 'Traffic recorded today can be decrypted once a large quantum computer exists, unless its key exchange was post-quantum. Refusing classical connections makes every agent use post-quantum key exchange; an agent that cannot is refused with a reason naming what to upgrade.')}
                </Typography>
                {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                <Typography variant="body2" sx={{ mb: 1 }} data-testid="post-quantum-state">
                    {status.required
                        ? t('postQuantum.card.statusRequired', 'Classical connections are refused.')
                        : t('postQuantum.card.statusAllowed', 'Classical connections are allowed.')}
                </Typography>
                <Typography variant="body2" sx={{ mb: 1 }}>
                    {t('postQuantum.card.counts', 'Hosts seen in the last 7 days: post-quantum {{pq}}, classical {{classical}}, not reporting {{unknown}}.', { pq: hosts.post_quantum, classical: hosts.classical, unknown: hosts.unknown })}
                </Typography>
                <Typography variant="body2" sx={{ mb: 1 }} data-testid="post-quantum-browser">
                    {t('postQuantum.card.browser', 'Your browser:')} {browserText}
                </Typography>
                {status.server_tls_library && (
                    <Typography variant="body2" sx={{ mb: 1 }}>
                        {t('postQuantum.card.server', "This server's nginx: {{library}}", { library: status.server_tls_library })}
                    </Typography>
                )}
                {status.server_fips && (
                    <Alert severity="info" sx={{ my: 1 }} data-testid="post-quantum-fips">
                        {t('postQuantum.card.serverFips', "This server runs in FIPS mode. It keeps the system nginx and its validated TLS library, which has no post-quantum key exchange yet, so connections to it stay classical and classical connections cannot be refused. FIPS mode and post-quantum key exchange cannot both be on until validated modules include ML-KEM.")}
                    </Alert>
                )}
                {!status.server_fips && (hosts.fips ?? 0) > 0 && (
                    <Alert severity="info" sx={{ my: 1 }} data-testid="post-quantum-fips-hosts">
                        {t('postQuantum.card.fipsHosts', 'Hosts in FIPS mode: {{fips}}. They stay classical until validated modules include ML-KEM, whatever their agent version. Refusing classical connections cuts them off.', { fips: hosts.fips })}
                    </Alert>
                )}
                {!status.can_change && (
                    <Alert severity="info" sx={{ my: 1 }}>{t('postQuantum.card.adminOnly', 'Only an administrator can change this setting.')}</Alert>
                )}
                {confirm && (
                    <Alert severity="warning" sx={{ my: 1 }} action={(
                        <Button color="inherit" size="small" disabled={saving}
                            onClick={() => void change(() => postQuantumService.require(true))}>
                            {t('postQuantum.card.requireAnyway', 'Refuse them anyway')}
                        </Button>
                    )}>
                        {confirm}
                    </Alert>
                )}
                <Box sx={{ mt: 1 }}>
                    {status.required ? (
                        <Button variant="outlined" disabled={saving || !status.can_change}
                            onClick={() => void change(() => postQuantumService.allow())}>
                            {t('postQuantum.card.allow', 'Allow classical connections')}
                        </Button>
                    ) : (
                        <Button variant="contained" disabled={saving || !canRequire} data-testid="post-quantum-require"
                            onClick={() => void change(() => postQuantumService.require(false))}>
                            {t('postQuantum.banner.readyAction', 'Refuse classical connections')}
                        </Button>
                    )}
                </Box>
                {!status.required && hosts.not_ready.length > 0 && (
                    <Box sx={{ mt: 2 }}>
                        <Typography variant="body2">{t('postQuantum.card.notReady', 'Not yet post-quantum:')}</Typography>
                        {hostList(hosts.not_ready)}
                    </Box>
                )}
                {status.required && status.left_out.length > 0 && (
                    <Box sx={{ mt: 2 }}>
                        <Typography variant="body2">{t('postQuantum.card.leftOut', 'Left out when classical connections were refused. They look down until their agents are upgraded by hand; allowing classical connections again readmits them:')}</Typography>
                        {hostList(status.left_out)}
                    </Box>
                )}
            </CardContent>
        </Card>
    );
};

export default PostQuantumCard;
