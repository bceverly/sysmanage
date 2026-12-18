// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Post-quantum key exchange (28.18; Bryan, 2026-12-06).  While classical
// connections are allowed, every page says how many hosts are classical or not
// reporting, so an admin can push their agent upgrades while they can still
// connect.  Once every counted host is post-quantum, an administrator is told
// everything looks good and taken to the setting that refuses classical
// connections.  Nothing shows once they are refused, before any host counts,
// or when the answer is not known (signed out, an older server).  With the
// post-quantum channel required (28.23), hosts without it are counted as
// waiting for their agent update (the upgrade lane), never as cut off.

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate } from 'react-router';
import { Alert, AlertTitle, Box, Button } from '@mui/material';
import { POST_QUANTUM_STATUS_EVENT, PostQuantumRefusal, PostQuantumStatus, postQuantumService } from '../Services/postQuantum';

export const POST_QUANTUM_SETTING = '/settings#configuration';
const HEIGHT_VAR = '--post-quantum-banner-height';

type BannerKind = 'refused' | 'lane' | 'server' | 'classical' | 'ready' | 'channelReady' | null;

/** Refusals from agents that proved their host identity.  A client that
 *  never did (an internet scanner, 2026-12-18) is listed on the settings card
 *  but raises no alarm. */
export const verifiedRefusals = (status: PostQuantumStatus): PostQuantumRefusal[] =>
    (status.refused ?? []).filter((row) => row.verified);

/** The banners no sysmanage.yaml setting hides: classical agents refused,
 *  then hosts in the upgrade lane (the channel required, 28.23: they receive
 *  only the agent update).  ``undefined`` when neither applies. */
function alwaysShown(status: PostQuantumStatus): BannerKind | undefined {
    const lane = status.channel?.required ? (status.hosts.channel_none ?? 0) : 0;
    if (status.required && verifiedRefusals(status).length > 0) return 'refused';
    if (lane > 0) return 'lane';
    return status.required ? null : undefined;
}

/** Classical connections are refused and every counted host -- its agent
 *  connection and its restate -- is post-quantum, but the post-quantum
 *  channel is only offered: the last step is to require it (2026-12-13:
 *  production sat there with no banner pointing at the setting). */
function channelReady(status: PostQuantumStatus): boolean {
    const h = status.hosts;
    const counted = h.post_quantum + h.classical + h.unknown;
    return status.required && !!status.channel?.offered && !status.channel.required
        && status.can_change && status.banner !== false && counted > 0
        && h.classical + h.unknown === 0 && (h.channel_authenticated ?? 0) === counted
        && (h.restate_classical ?? 0) === 0;
}

/** Which banner, if any, a status calls for. */
export function bannerKind(status: PostQuantumStatus | null): BannerKind {
    if (!status) return null;
    const shown = alwaysShown(status);
    if (shown === null && channelReady(status)) return 'channelReady';
    if (shown !== undefined) return shown;
    // sysmanage.yaml's security.post_quantum_banner: false (no UI switch).
    if (status.banner === false) return null;
    const { post_quantum: pq, classical, unknown } = status.hosts;
    if (pq + classical + unknown === 0) return null;
    // A FIPS server stays classical by choice (its validated TLS library has
    // no ML-KEM yet): the settings card says so, no banner nags about it --
    // unless sysmanage.yaml allows post-quantum there anyway.
    if (status.server_fips && !status.server_fips_override) return null;
    if (status.server_capable === false) return 'server';
    // FIPS-mode hosts are classical by policy, and an agent upgrade does not
    // change that, so they do not count as hosts to upgrade -- nor as ready.
    const fips = status.hosts.fips ?? 0;
    if (classical + unknown - fips > 0) return 'classical';
    if (fips > 0) return null;
    return status.can_change ? 'ready' : null;
}

const PostQuantumBanner: React.FC = () => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const { pathname } = useLocation();
    const [status, setStatus] = useState<PostQuantumStatus | null>(null);
    const ref = useRef<HTMLDivElement>(null);

    const check = useCallback(async () => {
        if (!localStorage.getItem('bearer_token')) {
            setStatus(null);
            return;
        }
        try {
            const view = await postQuantumService.get();
            setStatus(view?.status?.hosts ? view.status : null);
        } catch {
            setStatus(null);  // signed out, or a server older than this
        }
    }, []);

    useEffect(() => { void check(); }, [check, pathname]);
    useEffect(() => {
        const timer = globalThis.setInterval(() => void check(), 60000);
        return () => globalThis.clearInterval(timer);
    }, [check]);
    // Any status fetched or changed elsewhere (the settings card) shows here
    // at once.
    useEffect(() => {
        const follow = (event: Event) => setStatus((event as CustomEvent<PostQuantumStatus>).detail);
        globalThis.addEventListener(POST_QUANTUM_STATUS_EVENT, follow);
        return () => globalThis.removeEventListener(POST_QUANTUM_STATUS_EVENT, follow);
    }, []);

    const kind = bannerKind(status);

    // Reserve its height so it pushes the page down instead of covering it.
    useEffect(() => {
        const root = document.documentElement;
        const clear = () => root.style.setProperty(HEIGHT_VAR, '0px');
        if (!kind || !ref.current) {
            clear();
            return clear;
        }
        root.style.setProperty(HEIGHT_VAR, `${ref.current.offsetHeight}px`);
        return clear;
    }, [kind, status]);

    if (!kind || !status) {
        return null;
    }
    const hosts = status.hosts;
    const showHosts = (
        <Button color="inherit" variant="outlined" size="small" onClick={() => navigate('/hosts')}>
            {t('postQuantum.banner.showHosts', 'Show hosts')}
        </Button>
    );
    return (
        <Box
            ref={ref}
            data-testid="post-quantum-banner"
            data-kind={kind}
            sx={{
                // Below the navbar and the banners above it, above the page.
                position: 'fixed',
                top: 'calc(var(--security-banner-height, 0px) + var(--navbar-height, 7rem) + var(--migration-banner-height, 0px) + var(--threat-model-banner-height, 0px))',
                left: 0,
                right: 0,
                zIndex: 997,
            }}
        >
            {kind === 'refused' && (
                <Alert
                    severity="error"
                    variant="filled"
                    sx={{ borderRadius: 0 }}
                    action={(
                        <Button color="inherit" variant="outlined" size="small" onClick={() => navigate(POST_QUANTUM_SETTING)}>
                            {t('postQuantum.banner.refusedAction', 'Review')}
                        </Button>
                    )}
                >
                    <AlertTitle>{t('postQuantum.banner.refusedTitle', 'Classical connections were refused')}</AlertTitle>
                    {t('postQuantum.banner.refusedText', 'Agents tried to connect with classical key exchange and were refused: {{refused}} in the last 7 days. Review them: one you do not recognize may be a threat.', { refused: verifiedRefusals(status).length })}
                </Alert>
            )}
            {kind === 'lane' && (
                <Alert
                    severity="warning"
                    variant="filled"
                    sx={{ borderRadius: 0 }}
                    action={(
                        <Button color="inherit" variant="outlined" size="small" onClick={() => navigate(POST_QUANTUM_SETTING)}>
                            {t('postQuantum.banner.laneAction', 'Update their agents')}
                        </Button>
                    )}
                >
                    <AlertTitle>{t('postQuantum.banner.laneTitle', 'Hosts waiting for an agent update')}</AlertTitle>
                    {t('postQuantum.banner.laneText', 'The post-quantum channel is required, and {{count}} hosts connect without it. They are sent only the agent update, and their reports are not stored, until their agents are upgraded.', { count: status.hosts.channel_none ?? 0 })}
                </Alert>
            )}
            {kind === 'server' && (
                <Alert severity="warning" variant="filled" sx={{ borderRadius: 0 }}>
                    <AlertTitle>{t('postQuantum.banner.serverTitle', 'This server cannot offer post-quantum key exchange')}</AlertTitle>
                    {t('postQuantum.banner.serverText', "Its nginx uses {{library}}, so every connection uses classical key exchange, which a future quantum computer could decrypt from recorded traffic. Upgrade the server's operating system or nginx to one with OpenSSL 3.5 or later (or LibreSSL 4.3 or later).", { library: status.server_tls_library ?? '' })}
                </Alert>
            )}
            {kind === 'classical' && (
                <Alert severity="warning" variant="filled" sx={{ borderRadius: 0 }} action={showHosts}>
                    <AlertTitle>{t('postQuantum.banner.classicalTitle', 'Some hosts do not use post-quantum key exchange')}</AlertTitle>
                    {t('postQuantum.banner.classicalText', 'Post-quantum: {{pq}}. Classical: {{classical}}. Not reporting (their agents are too old to say): {{unknown}}. Traffic from the classical and not-reporting hosts could be recorded today and decrypted by a future quantum computer. Upgrade their agents while they can still connect; the Key exchange column in the Hosts list shows which ones.', { pq: hosts.post_quantum, classical: hosts.classical, unknown: hosts.unknown })}
                </Alert>
            )}
            {kind === 'ready' && (
                <Alert
                    severity="success"
                    variant="filled"
                    sx={{ borderRadius: 0 }}
                    action={(
                        <Button color="inherit" variant="outlined" size="small" onClick={() => navigate(POST_QUANTUM_SETTING)}>
                            {t('postQuantum.banner.readyAction', 'Refuse classical connections')}
                        </Button>
                    )}
                >
                    <AlertTitle>{t('postQuantum.banner.readyTitle', 'Every host uses post-quantum key exchange')}</AlertTitle>
                    {t('postQuantum.banner.readyText', 'Everything looks good. Refuse classical connections now, so no host can fall back to them.')}
                </Alert>
            )}
            {kind === 'channelReady' && (
                <Alert
                    severity="success"
                    variant="filled"
                    sx={{ borderRadius: 0 }}
                    action={(
                        <Button color="inherit" variant="outlined" size="small" sx={{ whiteSpace: 'nowrap' }}
                            onClick={() => navigate(POST_QUANTUM_SETTING)}>
                            {t('postQuantum.banner.channelReadyAction', 'Require the post-quantum channel')}
                        </Button>
                    )}
                >
                    <AlertTitle>{t('postQuantum.banner.channelReadyTitle', 'Every host is post-quantum')}</AlertTitle>
                    {t('postQuantum.banner.channelReadyText', 'Classical connections are refused, and all {{count}} hosts use post-quantum key exchange and the post-quantum channel. Require the channel now, so no agent can connect without it.', { count: status.hosts.post_quantum })}
                </Alert>
            )}
        </Box>
    );
};

export default PostQuantumBanner;
