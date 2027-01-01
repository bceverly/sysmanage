// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Agent certificates (ROADMAP 25.10): whether agents must present their
// client certificate, and who is not ready yet.  The rollout is off ->
// optional -> enforced; enforcing while hosts are not presenting would cut
// them off, so the server refuses it with their count until confirmed.

import React, { useCallback, useEffect, useState } from 'react';
import {
    Alert, Box, Button, Card, CardContent, CircularProgress, Divider, FormControl,
    InputLabel, List, ListItem, ListItemText, MenuItem, Select, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { certificateStatus } from './hostsColumns';
import {
    AgentCertificateMode, AgentCertificateSettings, CertificateRequestResult, agentCertificatesService,
} from '../Services/agentCertificates';
import { SecurityRoles } from '../Services/permissions';
import { usePermission } from '../Services/usePermission';

interface ApiError {
    response?: { status?: number; data?: { detail?: { code?: string; message?: string } | string } };
}

const detailOf = (err: unknown) => (err as ApiError)?.response?.data?.detail;

const AgentCertificatesCard: React.FC = () => {
    const { t } = useTranslation();
    const [data, setData] = useState<AgentCertificateSettings | null>(null);
    const [mode, setMode] = useState<AgentCertificateMode>('optional');
    const [error, setError] = useState<string | null>(null);
    const [confirm, setConfirm] = useState<string | null>(null);
    const [saving, setSaving] = useState(false);
    const [asking, setAsking] = useState(false);
    const [asked, setAsked] = useState<CertificateRequestResult | null>(null);
    // Changing the mode needs Manage Server Settings (the server checks).
    const canManage = usePermission(SecurityRoles.MANAGE_SERVER_SETTINGS);

    const load = useCallback(async () => {
        try {
            const settings = await agentCertificatesService.get();
            if (!settings?.fleet) throw new Error('unexpected response');
            setData(settings);
            setMode(settings.mode);
            setError(null);
        } catch {
            setError(t('agentCertificates.loadError', 'Could not load the agent certificate settings.'));
        }
    }, [t]);

    useEffect(() => { void load(); }, [load]);

    const save = async (force: boolean) => {
        setSaving(true);
        setError(null);
        try {
            const settings = await agentCertificatesService.setMode(mode, force);
            setData(settings);
            setMode(settings.mode);
            setConfirm(null);
        } catch (err) {
            const detail = detailOf(err);
            if (typeof detail === 'object' && detail?.code === 'hosts_not_presenting') {
                setConfirm(detail.message ?? '');
            } else {
                setError(t('agentCertificates.saveError', 'Could not save the agent certificate setting.'));
            }
        } finally {
            setSaving(false);
        }
    };

    // 28.4: the upgrade path -- every host not presenting asks now.
    const askAll = async () => {
        setAsking(true);
        setError(null);
        try {
            setAsked(await agentCertificatesService.requestCertificates());
        } catch {
            setError(t('agentCertificates.requestError', 'Could not ask the hosts for a certificate.'));
        } finally {
            setAsking(false);
        }
    };

    if (!data) {
        return error ? <Alert severity="error">{error}</Alert> : <CircularProgress size={24} />;
    }

    const modeHelp: Record<AgentCertificateMode, string> = {
        off: t('agentCertificates.modeOffHelp', 'Client certificates are ignored. Agents connect with their host token alone.'),
        optional: t('agentCertificates.modeOptionalHelp', 'A certificate an agent presents must be valid for its host; an agent with none still connects on its host token.'),
        enforced: t('agentCertificates.modeEnforcedHelp', 'Every approved host must present a valid certificate. A host without a current one may still request one, and nothing else.'),
    };
    const { fleet } = data;

    return (
        <Card variant="outlined" sx={{ mb: 2 }}>
            <CardContent>
                <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                    {t('agentCertificates.title', 'Agent certificates (mutual TLS)')}
                </Typography>
                <Divider sx={{ my: 1.5 }} />
                <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
                    {t('agentCertificates.intro', 'Each agent gets a client certificate for a key it generates itself, renews it before it expires, and presents it on every connection. Agents also pin this server, so a proxy or another server presenting a different certificate is refused.')}
                </Typography>
                {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                <Box sx={{ display: 'flex', gap: 2, alignItems: 'center', maxWidth: 480, mb: 1 }}>
                    <FormControl size="small" fullWidth>
                        <InputLabel id="agent-cert-mode">{t('agentCertificates.mode', 'Mode')}</InputLabel>
                        <Select labelId="agent-cert-mode" label={t('agentCertificates.mode', 'Mode')} value={mode} disabled={!canManage}
                            onChange={e => { setMode(e.target.value); setConfirm(null); }}>
                            <MenuItem value="off">{t('agentCertificates.modeOff', 'Off')}</MenuItem>
                            <MenuItem value="optional">{t('agentCertificates.modeOptional', 'Optional')}</MenuItem>
                            <MenuItem value="enforced">{t('agentCertificates.modeEnforced', 'Enforced')}</MenuItem>
                        </Select>
                    </FormControl>
                    {/* Never wraps: the fullWidth select squeezed "Save" onto two lines (2026-12-13). */}
                    {canManage && (
                        <Button variant="contained" disabled={saving || mode === data.mode} onClick={() => void save(false)}
                            sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
                            {t('common.save', 'Save')}
                        </Button>
                    )}
                </Box>
                <Typography variant="caption" component="p" sx={{ color: 'text.secondary', mb: 2 }}>
                    {modeHelp[mode]}
                </Typography>
                {data.recommended_mode && data.mode !== data.recommended_mode && (
                    <Alert severity="info" sx={{ mb: 2 }}>
                        {t('agentCertificates.recommendEnforce', 'Recommended: Enforced. New installations enforce agent certificates; this installation keeps its current mode until you change it. Enforce once every host presents a valid certificate.')}
                    </Alert>
                )}
                {data.mode !== 'off' && data.nginx_proxy_status === 'not_sent' && (
                    <Alert severity="warning" sx={{ mb: 2 }}>
                        {t('agentCertificates.proxySecretNotSent', 'nginx does not send the proxy secret of this server, so agent certificates are ignored. With Optional, hosts are accepted on their host token; with Enforced, hosts that have a certificate are refused. Install the nginx site file from the server package, then reload nginx.')}
                    </Alert>
                )}
                {data.mode !== 'off' && data.nginx_proxy_status === 'not_configured' && (
                    <Alert severity="warning" sx={{ mb: 2 }}>
                        {t('agentCertificates.proxySecretMissing', 'This server has no nginx proxy secret, so agent certificates are ignored. Reinstall or upgrade the server package to create it.')}
                    </Alert>
                )}
                {data.mode === 'enforced' && data.installation_default === 'applied' && !data.certificates_received && (
                    <Alert severity="warning" sx={{ mb: 2 }}>
                        {t('agentCertificates.notCheckedYet', 'Certificates are enforced, but nginx has not passed any agent certificate on yet, so hosts are still accepted on their host token. The next server package upgrade adds the nginx settings that ask agents for their certificates.')}
                    </Alert>
                )}
                {confirm !== null && (
                    <Alert severity="warning" sx={{ mb: 2 }} action={
                        <Button color="inherit" size="small" disabled={saving} onClick={() => void save(true)}>
                            {t('agentCertificates.enforceAnyway', 'Enforce anyway')}
                        </Button>
                    }>
                        {confirm}
                    </Alert>
                )}
                <Typography variant="body2">
                    {t('agentCertificates.fleet', '{{presenting}} of {{approved}} approved hosts present a valid certificate; {{expiring}} renewing, {{expired}} expired.', {
                        presenting: fleet.presenting, approved: fleet.approved,
                        expiring: fleet.expiring, expired: fleet.expired,
                    })}
                </Typography>
                {fleet.approved > 0 && fleet.presenting === 0 && (
                    <Alert severity="info" sx={{ mt: 1 }}>
                        {t('agentCertificates.noneYet', 'No host presents a certificate yet. Agents get one when they are updated; nginx asks for it once the server package has added its agent certificate settings (an upgrade does this when the SysManage CA exists).')}
                    </Alert>
                )}
                {fleet.not_ready.length > 0 && canManage && (
                    <Box sx={{ mt: 1 }}>
                        <Button variant="outlined" size="small" disabled={asking} onClick={() => void askAll()}>
                            {t('agentCertificates.requestNow', 'Ask these hosts for a certificate now')}
                        </Button>
                        <Typography variant="caption" component="p" sx={{ color: 'text.secondary', mt: 0.5 }}>
                            {t('agentCertificates.requestHelp', 'Each agent asks for its certificate now and reconnects to present it, instead of waiting for its daily check.')}
                        </Typography>
                    </Box>
                )}
                {asked && (
                    <Alert severity={asked.agent_too_old.length || asked.failed ? 'warning' : 'success'} sx={{ mt: 1 }}>
                        {t('agentCertificates.requested', '{{count}} hosts asked for a certificate.', { count: asked.requested })}
                        {asked.failed > 0 && (' ' + t('agentCertificates.requestSomeFailed', 'Some hosts could not be asked ({{failed}}); see the server log.', { failed: asked.failed }))}
                        {asked.agent_too_old.length > 0 && (
                            <>
                                {' ' + t('agentCertificates.tooOld', 'These agents are too old to request a certificate; update them first:')}
                                {' ' + asked.agent_too_old.map(host => host.fqdn).join(', ')}
                            </>
                        )}
                    </Alert>
                )}
                {fleet.not_ready.length > 0 && (
                    <List dense sx={{ mt: 1 }}>
                        {fleet.not_ready.map(host => (
                            <ListItem key={host.id} disableGutters>
                                <ListItemText primary={host.fqdn}
                                    secondary={certificateStatus(t, host.status)?.label ?? host.status} />
                            </ListItem>
                        ))}
                    </List>
                )}
            </CardContent>
        </Card>
    );
};

export default AgentCertificatesCard;
