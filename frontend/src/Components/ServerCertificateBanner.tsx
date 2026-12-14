// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The server's own TLS certificate (28.29; Bryan, 2026-12-14).  Every page
// says when a stronger certificate exists: one meeting current classical
// guidance (an RSA key under 2048 bits or a SHA-1 signature is not), or a
// post-quantum one from this server's own issuer or another vendor.  Before
// recommending a post-quantum certificate, the server checks that every
// connected agent could validate it; if any could not, the banner says to
// upgrade them first.  The server decides which banner (``kind``); only
// sysmanage.yaml's security.server_certificate_banner hides it, never the UI.
// It follows the status the post-quantum banner fetches, so no extra polling.

import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useNavigate } from 'react-router';
import { Alert, AlertTitle, Box, Button } from '@mui/material';
import {
    POST_QUANTUM_STATUS_EVENT, PostQuantumStatus, ServerCertificateStatus,
} from '../Services/postQuantum';
import { POST_QUANTUM_SETTING } from './PostQuantumBanner';

const HEIGHT_VAR = '--server-certificate-banner-height';

/** The banner to show, or null: the server's kind unless the yaml hides it. */
export function certificateBannerKind(status?: ServerCertificateStatus | null) {
    if (!status || status.banner === false) return null;
    return status.kind ?? null;
}

/** Readable names for the weaknesses the server found. */
export function weaknessText(t: TFunction, codes: string[]): string {
    const names: Record<string, string> = {
        rsa_small: t('serverCertificate.weakness.rsaSmall', 'an RSA key under 2048 bits'),
        ec_small: t('serverCertificate.weakness.ecSmall', 'an elliptic-curve key under 256 bits'),
        dsa: t('serverCertificate.weakness.dsa', 'a DSA key'),
        weak_hash: t('serverCertificate.weakness.weakHash', 'a SHA-1 or MD5 signature'),
    };
    return Array.from(new Set(codes)).map((code) => names[code] ?? code).join(', ');
}

const ServerCertificateBanner: React.FC = () => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const [status, setStatus] = useState<ServerCertificateStatus | null>(null);
    const ref = useRef<HTMLDivElement>(null);

    useEffect(() => {
        const follow = (event: Event) => {
            const detail = (event as CustomEvent<PostQuantumStatus>).detail;
            setStatus(detail?.server_certificate ?? null);
        };
        globalThis.addEventListener(POST_QUANTUM_STATUS_EVENT, follow);
        return () => globalThis.removeEventListener(POST_QUANTUM_STATUS_EVENT, follow);
    }, []);

    const kind = certificateBannerKind(status);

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

    if (!kind || !status) return null;
    const leaf = status.report?.leaf;
    const vendors = status.available.map((vendor) => vendor.name).join(', ');
    const issuer = status.issuer_vendor;
    const details = (
        <Button color="inherit" variant="outlined" size="small" sx={{ whiteSpace: 'nowrap' }}
            onClick={() => navigate(POST_QUANTUM_SETTING)}>
            {t('serverCertificate.banner.details', 'Details')}
        </Button>
    );
    const codes = (status.report?.weaknesses ?? []).map((item) => item.code);
    const severity = kind === 'weak' ? 'error' : 'warning';
    return (
        <Box
            ref={ref}
            data-testid="server-certificate-banner"
            data-kind={kind}
            sx={{
                position: 'fixed',
                top: 'calc(var(--security-banner-height, 0px) + var(--navbar-height, 7rem) + var(--migration-banner-height, 0px) + var(--threat-model-banner-height, 0px) + var(--post-quantum-banner-height, 0px))',
                left: 0,
                right: 0,
                zIndex: 996,
            }}
        >
            <Alert severity={severity} variant="filled" sx={{ borderRadius: 0 }} action={details}>
                {kind === 'weak' && (<>
                    <AlertTitle>{t('serverCertificate.banner.weakTitle', "This server's TLS certificate is below current guidance")}</AlertTitle>
                    {t('serverCertificate.banner.weakText', 'The certificate clients see has {{problems}}. Clients may refuse it, and it protects less than current guidance requires. Replace it with one that has an RSA key of at least 2048 bits or an ECDSA P-256 key, signed with SHA-256 or stronger: any certificate authority issues these, Let\'s Encrypt at no cost.', { problems: weaknessText(t, codes) })}
                </>)}
                {kind === 'agents_first' && (<>
                    <AlertTitle>{t('serverCertificate.banner.agentsFirstTitle', 'Post-quantum certificates exist, but some agents could not use one yet')}</AlertTitle>
                    {t('serverCertificate.banner.agentsFirstText', '{{vendors}} issue post-quantum (ML-DSA) certificates. Connected agents that could not validate one yet: {{agents}}. They would be cut off if this server switched, so upgrade them first; the details list them.', { vendors, agents: status.agents.cannot + status.agents.unknown })}
                </>)}
                {kind === 'issuer_offers' && issuer && (<>
                    <AlertTitle>{t('serverCertificate.banner.issuerTitle', 'Your certificate authority offers post-quantum certificates')}</AlertTitle>
                    {t('serverCertificate.banner.issuerText', "This server's certificate from {{issuer}} is classical ({{algorithm}}). {{issuer}} now issues post-quantum certificates ({{products}}), and every connected agent can validate one. Check that the browsers you use for this console accept it too, then switch: {{url}}", { issuer: issuer.name, algorithm: leaf?.signature_algorithm ?? '', products: issuer.products, url: issuer.url ?? '' })}
                </>)}
                {kind === 'pq_available' && (<>
                    <AlertTitle>{t('serverCertificate.banner.availableTitle', 'A stronger, post-quantum certificate is available')}</AlertTitle>
                    {t('serverCertificate.banner.availableText', "This server's certificate is classical ({{algorithm}}). Post-quantum certificates are issued by {{vendors}}, and every connected agent can validate one. Check that the browsers you use for this console accept it too before you switch.", { algorithm: leaf?.signature_algorithm ?? '', vendors })}
                </>)}
            </Alert>
        </Box>
    );
};

export default ServerCertificateBanner;
