// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The certificate this server's nginx presents (28.29), on the post-quantum
// card: issuer, algorithms, key, expiry and ACME guess for the leaf and its
// chain; which connected agents could not validate an ML-DSA certificate;
// and the shipped list of vendors with their post-quantum status.

import React from 'react';
import {
    Alert, Box, Button, Divider, Link, List, ListItem, ListItemText, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import type { CertificateInfo, CertificateVendor, ServerCertificateStatus } from '../Services/postQuantum';
import { certificateBannerKind, weaknessText } from './ServerCertificateBanner';

interface Props {
    status?: ServerCertificateStatus | null;
    canChange: boolean;
    saving: boolean;
    onRefresh: () => void;
}

const keyText = (info: CertificateInfo) => {
    const key = info.key;
    if (key.curve) return `${key.type} ${key.curve}`;
    return key.bits ? `${key.type} ${key.bits}` : key.type;
};

const vendorStatus = (t: TFunction, vendor: CertificateVendor) => {
    const labels: Record<string, string> = {
        available: t('serverCertificate.vendor.available', 'available'),
        announced: t('serverCertificate.vendor.announced', 'announced'),
        preview: t('serverCertificate.vendor.preview', 'preview only'),
        none: t('serverCertificate.vendor.none', 'none yet'),
        unknown: t('serverCertificate.vendor.unknown', 'not confirmed'),
    };
    const label = labels[vendor.status] ?? vendor.status;
    return vendor.target_date
        ? t('serverCertificate.vendor.target', '{{status}}, target {{date}}', { status: label, date: vendor.target_date })
        : label;
};

const ServerCertificateSection: React.FC<Props> = ({ status, canChange, saving, onRefresh }) => {
    const { t } = useTranslation();
    if (!status) return null;
    const report = status.report;
    const leaf = report?.leaf;
    const errors: Record<string, string> = {
        no_https_name: t('serverCertificate.error.noHttps', 'This console is not served over HTTPS under a known name, and no certificate file was found.'),
        handshake_failed: t('serverCertificate.error.handshake', 'The TLS handshake to this server failed, and no certificate file was found.'),
    };
    const pq = report?.strength === 'post_quantum';
    const acme: Record<string, string> = {
        likely: t('serverCertificate.acmeLikely', 'likely'),
        possible: t('serverCertificate.acmePossible', 'possibly'),
        unlikely: t('serverCertificate.acmeUnlikely', 'probably not'),
    };
    const kind = certificateBannerKind(status);
    return (
        <Box sx={{ mt: 2 }} data-testid="server-certificate">
            <Divider sx={{ mb: 1.5 }} />
            <Typography variant="subtitle2" sx={{ fontWeight: 600, mb: 1 }}>
                {t('serverCertificate.title', "This server's TLS certificate")}
            </Typography>
            {!leaf && (
                <Typography variant="body2" sx={{ mb: 1 }} data-testid="server-certificate-missing">
                    {(report?.error && errors[report.error]) || t('serverCertificate.notRead', 'Not read yet. The server reads it a few minutes after it starts, then every six hours.')}
                </Typography>
            )}
            {leaf && (
                <Box sx={{ mb: 1 }}>
                    <Typography variant="body2">
                        {t('serverCertificate.issuedTo', 'Issued to: {{name}}', { name: leaf.subject_cn ?? leaf.subject })}
                    </Typography>
                    <Typography variant="body2">
                        {t('serverCertificate.issuedBy', 'Issued by: {{name}}', { name: leaf.self_signed ? t('serverCertificate.selfSigned', 'itself (self-signed)') : leaf.issuer })}
                    </Typography>
                    <Typography variant="body2" data-testid="server-certificate-algorithms">
                        {t('serverCertificate.algorithms', 'Signature: {{signature}}. Key: {{key}}.', { signature: leaf.signature_algorithm, key: keyText(leaf) })}
                    </Typography>
                    <Typography variant="body2">
                        {t('serverCertificate.expires', 'Expires: {{date}} ({{days}} days left)', { date: leaf.not_after.slice(0, 10), days: leaf.days_left })}
                    </Typography>
                    <Typography variant="body2" data-testid="server-certificate-pq">
                        {pq
                            ? t('serverCertificate.isPq', 'Post-quantum: yes')
                            : t('serverCertificate.isClassical', 'Post-quantum: no (classical)')}
                    </Typography>
                    <Typography variant="body2">
                        {t('serverCertificate.acme', 'Issued through ACME: {{guess}}', { guess: acme[report?.acme ?? 'unlikely'] })}
                    </Typography>
                    {(report?.chain ?? []).map((cert) => (
                        <Typography key={cert.subject + cert.not_after} variant="body2" sx={{ color: 'text.secondary' }}>
                            {t('serverCertificate.chainEntry', 'Chain: {{name}}, {{signature}}, {{key}}', { name: cert.subject_cn ?? cert.subject, signature: cert.signature_algorithm, key: keyText(cert) })}
                        </Typography>
                    ))}
                    {(report?.weaknesses ?? []).length > 0 && (
                        <Alert severity="error" sx={{ my: 1 }}>
                            {t('serverCertificate.weakList', 'Below current guidance: {{problems}}.', { problems: weaknessText(t, (report?.weaknesses ?? []).map((item) => item.code)) })}
                        </Alert>
                    )}
                </Box>
            )}
            <Typography variant="body2" sx={{ mb: 1 }} data-testid="server-certificate-agents">
                {t('serverCertificate.agents', 'Connected agents that can validate an ML-DSA certificate: {{can}}. Cannot yet: {{cannot}}. Not reporting: {{unknown}}.', status.agents)}
            </Typography>
            {status.agents.blocking.length > 0 && (
                <List dense data-testid="server-certificate-blocking">
                    {status.agents.blocking.map((row) => (
                        <ListItem key={`${row.tenant_id ?? ''}${row.id}`} disableGutters>
                            <ListItemText
                                primary={row.fqdn ?? row.id}
                                secondary={row.capability === 'cannot'
                                    ? t('serverCertificate.agentCannot', 'cannot validate ML-DSA: upgrade its agent ({{library}})', { library: row.tls_library ?? row.pq_channel ?? '' })
                                    : t('serverCertificate.agentUnknown', 'not reporting: its agent is too old to say')}
                            />
                        </ListItem>
                    ))}
                </List>
            )}
            <Typography variant="body2" sx={{ mt: 1 }}>
                {t('serverCertificate.vendorsTitle', 'Post-quantum certificates by vendor (list reviewed {{date}}):', { date: status.vendors_reviewed ?? '' })}
            </Typography>
            <List dense data-testid="server-certificate-vendors">
                {status.vendors.map((vendor) => (
                    <ListItem key={vendor.id} disableGutters>
                        <ListItemText
                            primary={vendor.url
                                ? <Link href={vendor.url} target="_blank" rel="noopener noreferrer">{vendor.name}</Link>
                                : vendor.name}
                            secondary={[vendorStatus(t, vendor), vendor.products].filter(Boolean).join(' - ')}
                        />
                    </ListItem>
                ))}
            </List>
            {kind === null && status.kind && (
                <Alert severity="info" sx={{ my: 1 }}>
                    {t('serverCertificate.bannerHidden', 'The banner about this certificate is hidden by security.server_certificate_banner: false in sysmanage.yaml.')}
                </Alert>
            )}
            <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
                {t('serverCertificate.bannerHowTo', 'To hide the banner about this certificate, set security.server_certificate_banner: false in sysmanage.yaml and restart SysManage.')}
            </Typography>
            <Button variant="outlined" size="small" disabled={saving || !canChange} onClick={onRefresh}
                data-testid="server-certificate-refresh">
                {t('serverCertificate.refresh', 'Check again')}
            </Button>
        </Box>
    );
};

export default ServerCertificateSection;
