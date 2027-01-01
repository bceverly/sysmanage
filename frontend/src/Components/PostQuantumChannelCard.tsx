// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The post-quantum channel inside the agent connection (28.23): the key
// agents pin (shown so an operator can compare it with what an agent logged,
// or configure it on agents up front), which hosts use the channel, and the
// switch that requires it.  Required, an agent without it is not cut off: it
// is sent only the agent update until it is upgraded (pq_upgrade_lane.py).

import React, { useCallback, useEffect, useState } from 'react';
import {
    Alert, Box, Button, Card, CardContent, Divider, List, ListItem, ListItemText, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { PostQuantumView, postQuantumService } from '../Services/postQuantum';

interface ApiError {
    response?: { data?: { detail?: { code?: string; message?: string } | string } | string };
}

const detailOf = (err: unknown) => {
    const data = (err as ApiError)?.response?.data;
    return typeof data === 'object' && typeof data?.detail === 'object' ? data.detail : undefined;
};

const PostQuantumChannelCard: React.FC = () => {
    const { t } = useTranslation();
    const [data, setData] = useState<PostQuantumView | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [confirm, setConfirm] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const [updates, setUpdates] = useState<Record<string, 'sent' | 'failed'>>({});

    const load = useCallback(async () => {
        try {
            const view = await postQuantumService.get();
            if (!view?.status?.hosts) throw new Error('unexpected response');
            setData(view);
        } catch {
            setError(t('postQuantum.channel.loadError', 'Could not load the post-quantum channel settings.'));
        }
    }, [t]);

    useEffect(() => { void load(); }, [load]);

    const change = async (action: () => Promise<PostQuantumView>) => {
        setSaving(true);
        setError(null);
        try {
            const view = await action();
            if (!view?.status?.hosts) throw new Error('unexpected response');
            setData(view);
            setConfirm(null);
        } catch (err) {
            const detail = detailOf(err);
            const message = detail?.message ?? t('postQuantum.card.saveError', 'Could not change the setting.');
            if (detail?.code === 'hosts_not_ready') setConfirm(message);
            else setError(message);
        } finally {
            setSaving(false);
        }
    };

    const updateAgents = async (ids: string[]) => {
        const results = await Promise.all(ids.map(async (id) => {
            try {
                await postQuantumService.updateAgent(id);
                return [id, 'sent'] as const;
            } catch {
                return [id, 'failed'] as const;
            }
        }));
        setUpdates((prev) => ({ ...prev, ...Object.fromEntries(results) }));
    };

    if (!data) {
        return error ? <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert> : null;
    }
    const { status } = data;
    const channel = status.channel;
    const hosts = status.hosts;
    const authenticated = hosts.channel_authenticated ?? 0;
    const notReady = hosts.channel_not_ready ?? [];
    const canRequire = status.can_change && !!channel?.offered && authenticated > 0;
    // Required: the hosts that connect without it are in the upgrade lane.
    const lane = channel?.required ? notReady.filter((row) => row.pq_channel === 'none') : [];

    // What a host in the upgrade lane shows under its name.
    const laneStatus = (id: string): string => {
        if (updates[id] === 'sent') {
            return t('postQuantum.channel.updateSent', 'Update sent; it shows here until the agent reconnects with the channel.');
        }
        if (updates[id] === 'failed') {
            return t('postQuantum.channel.updateFailed', 'Could not send the update (it needs the Update Agent role).');
        }
        return t('postQuantum.channel.hostLane', 'upgrade only: receives nothing but the agent update');
    };

    return (
        <Card variant="outlined" sx={{ mb: 2 }} data-testid="post-quantum-channel-card">
            <CardContent>
                <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                    {t('postQuantum.channel.title', 'Post-quantum agent channel')}
                </Typography>
                <Divider sx={{ my: 1.5 }} />
                <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
                    {t('postQuantum.channel.intro', "Inside every agent connection, the agent and this server run a second key exchange that is authenticated with this server's ML-DSA key, and then encrypt every message with it. A middleman with a forged TLS certificate can then neither read commands nor send its own.")}
                </Typography>
                {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                {!channel?.offered && (
                    <Alert severity="warning" sx={{ mb: 2 }} data-testid="post-quantum-channel-unavailable">
                        {t('postQuantum.channel.unavailable', "This server cannot run the post-quantum channel: its crypto library has no ML-KEM or ML-DSA, or its ML-DSA identity key is missing. Agents connect without it.")}
                    </Alert>
                )}
                {channel?.key_sha256 && (
                    <Box sx={{ mb: 1.5 }}>
                        <Typography variant="body2">
                            {t('postQuantum.channel.fingerprint', "This server's post-quantum key (SHA-256). Agents log the key they pin; compare the two. To trust nothing classical even on first contact, set it as security.server_pq_key_sha256 in the agent's configuration:")}
                        </Typography>
                        <Typography variant="body2" sx={{ fontFamily: 'monospace', wordBreak: 'break-all', mt: 0.5 }} data-testid="post-quantum-channel-key">
                            {channel.key_sha256}
                        </Typography>
                    </Box>
                )}
                <Typography variant="body2" sx={{ mb: 1 }} data-testid="post-quantum-channel-state">
                    {channel?.required
                        ? t('postQuantum.channel.statusLane', 'The post-quantum channel is required. An agent without it is sent only the agent update, and its reports are not stored, until it is upgraded.')
                        : t('postQuantum.channel.statusAllowed', 'Agents without the post-quantum channel are accepted.')}
                </Typography>
                <Typography variant="body2" sx={{ mb: 1 }}>
                    {t('postQuantum.channel.counts', 'Hosts seen in the last 7 days: with the channel {{with}}, without it {{without}}, not yet known {{unknown}}.', { with: authenticated, without: hosts.channel_none ?? 0, unknown: hosts.channel_unknown ?? 0 })}
                </Typography>
                {!status.can_change && (
                    <Alert severity="info" sx={{ my: 1 }}>{t('postQuantum.card.adminOnly', 'Only an administrator can change this setting.')}</Alert>
                )}
                {confirm && (
                    <Alert severity="warning" sx={{ my: 1 }} action={(
                        <Button color="inherit" size="small" disabled={saving}
                            onClick={() => void change(() => postQuantumService.requireChannel(true))}>
                            {t('postQuantum.channel.requireAnyway', 'Require it anyway')}
                        </Button>
                    )}>
                        {confirm}
                    </Alert>
                )}
                <Box sx={{ mt: 1 }}>
                    {channel?.required ? (
                        <Button variant="outlined" disabled={saving || !status.can_change}
                            onClick={() => void change(() => postQuantumService.allowWithoutChannel())}>
                            {t('postQuantum.channel.allow', 'Accept agents without the channel')}
                        </Button>
                    ) : (
                        <Button variant="contained" disabled={saving || !canRequire} data-testid="post-quantum-channel-require"
                            onClick={() => void change(() => postQuantumService.requireChannel(false))}>
                            {t('postQuantum.channel.requireLane', 'Require the post-quantum channel')}
                        </Button>
                    )}
                </Box>
                {!channel?.required && notReady.length > 0 && (
                    <Box sx={{ mt: 2 }}>
                        <Typography variant="body2">{t('postQuantum.channel.notReady', 'Without the post-quantum channel:')}</Typography>
                        <List dense data-testid="post-quantum-channel-hosts">
                            {notReady.map((row) => (
                                <ListItem key={`${row.tenant_id ?? ''}${row.id}`} disableGutters>
                                    <ListItemText
                                        primary={row.fqdn ?? row.id}
                                        secondary={row.pq_channel === 'none'
                                            ? t('postQuantum.channel.hostNone', 'connected without it (older agent, or no ML-KEM / ML-DSA in its crypto library)')
                                            : t('postQuantum.channel.hostUnknown', 'not connected since this server was upgraded')}
                                    />
                                </ListItem>
                            ))}
                        </List>
                    </Box>
                )}
                {lane.length > 0 && (
                    <Box sx={{ mt: 2 }}>
                        <Alert severity="warning" sx={{ mb: 1 }} data-testid="post-quantum-channel-lane"
                            action={(
                                <Button color="inherit" size="small" data-testid="post-quantum-channel-update-all"
                                    onClick={() => void updateAgents(lane.map((row) => row.id))}>
                                    {t('postQuantum.channel.updateAll', 'Update all their agents')}
                                </Button>
                            )}>
                            {t('postQuantum.channel.laneIntro', 'These hosts get only the agent update until they connect with the channel. A host whose crypto library has no ML-KEM or ML-DSA (FIPS mode, for example) stays here after the update.')}
                        </Alert>
                        <List dense data-testid="post-quantum-channel-lane-hosts">
                            {lane.map((row) => (
                                <ListItem key={`${row.tenant_id ?? ''}${row.id}`} disableGutters
                                    secondaryAction={(
                                        <Button size="small" disabled={updates[row.id] === 'sent'}
                                            onClick={() => void updateAgents([row.id])}>
                                            {t('postQuantum.channel.updateAgent', 'Update agent')}
                                        </Button>
                                    )}>
                                    <ListItemText
                                        primary={row.fqdn ?? row.id}
                                        secondary={laneStatus(row.id)}
                                    />
                                </ListItem>
                            ))}
                        </List>
                    </Box>
                )}
            </CardContent>
        </Card>
    );
};

export default PostQuantumChannelCard;
