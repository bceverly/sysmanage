// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The FreeBSD pkg fields of the Add Repository dialog.  A repository is
// added signed -- pkg checks it with a public key file or a fingerprints
// directory already on the host -- unless it is explicitly marked as an
// unsigned internal repository, which shows a warning (ROADMAP 28.6).

import React from 'react';
import {
    Alert,
    Box,
    Checkbox,
    FormControlLabel,
    TextField,
    Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

export type FreeBsdSignatureType = 'pubkey' | 'fingerprints';

export interface FreeBsdRepoValues {
    name: string;
    url: string;
    signatureType: FreeBsdSignatureType;
    signaturePath: string;
    allowUnsigned: boolean;
}

export const EMPTY_FREEBSD_REPO: FreeBsdRepoValues = {
    name: '',
    url: '',
    signatureType: 'pubkey',
    signaturePath: '',
    allowUnsigned: false,
};

/** The request fields the API takes for these values. */
export const freeBsdSignaturePayload = (
    values: FreeBsdRepoValues,
): { signature_type?: FreeBsdSignatureType; signature_path?: string; allow_unsigned?: boolean } =>
    values.allowUnsigned
        ? { allow_unsigned: true }
        : { signature_type: values.signatureType, signature_path: values.signaturePath.trim() };

/** True when the values name a signature or explicitly allow none. */
export const freeBsdSignatureComplete = (values: FreeBsdRepoValues): boolean =>
    values.allowUnsigned || values.signaturePath.trim() !== '';

interface FreeBsdRepoFieldsProps {
    values: FreeBsdRepoValues;
    onChange: (values: FreeBsdRepoValues) => void;
}

const FreeBsdRepoFields: React.FC<FreeBsdRepoFieldsProps> = ({ values, onChange }) => {
    const { t } = useTranslation();
    const set = (patch: Partial<FreeBsdRepoValues>) => onChange({ ...values, ...patch });
    const pathLabel = values.signatureType === 'pubkey'
        ? t('thirdPartyRepos.signaturePathPubkey', 'Public key file on the host')
        : t('thirdPartyRepos.signaturePathFingerprints', 'Fingerprints directory on the host');

    return (
        <>
            <TextField
                autoFocus
                fullWidth
                label={t('thirdPartyRepos.pkgRepoName', 'Repository Name')}
                value={values.name}
                onChange={(e) => set({ name: e.target.value })}
                sx={{ mb: 2 }}
                helperText={t('thirdPartyRepos.pkgRepoNameHelp', 'e.g., my-custom-repo')}
            />
            <TextField
                fullWidth
                label={t('thirdPartyRepos.pkgRepoUrl', 'Repository URL')}
                value={values.url}
                onChange={(e) => set({ url: e.target.value })}
                sx={{ mb: 2 }}
                helperText={t('thirdPartyRepos.pkgRepoUrlHelp', 'e.g., https://example.com/packages')}
            />
            <TextField
                select
                fullWidth
                label={t('thirdPartyRepos.signatureType', 'Signature type')}
                value={values.signatureType}
                onChange={(e) => set({ signatureType: e.target.value as FreeBsdSignatureType })}
                disabled={values.allowUnsigned}
                sx={{ mb: 2 }}
                slotProps={{ select: { native: true } }}
            >
                <option value="pubkey">{t('thirdPartyRepos.signaturePubkey', 'Public key (pubkey)')}</option>
                <option value="fingerprints">
                    {t('thirdPartyRepos.signatureFingerprints', 'Fingerprints directory (fingerprints)')}
                </option>
            </TextField>
            <TextField
                fullWidth
                label={pathLabel}
                value={values.signaturePath}
                onChange={(e) => set({ signaturePath: e.target.value })}
                disabled={values.allowUnsigned}
                sx={{ mb: 1 }}
                helperText={t(
                    'thirdPartyRepos.signaturePathHelp',
                    'A root-owned path under /etc, /usr/local/etc or /usr/share/keys, e.g. /usr/local/etc/ssl/my-repo.pub',
                )}
            />
            <FormControlLabel
                control={
                    <Checkbox
                        checked={values.allowUnsigned}
                        onChange={(e) => set({ allowUnsigned: e.target.checked })}
                    />
                }
                label={t('thirdPartyRepos.allowUnsigned', 'Allow unsigned (internal repository)')}
                sx={{ mb: 1 }}
            />
            {values.allowUnsigned && (
                <Alert severity="warning" sx={{ mb: 2 }}>
                    {t(
                        'thirdPartyRepos.allowUnsignedWarning',
                        'pkg will install packages from this repository without checking any signature. Use this only for an internal repository you control.',
                    )}
                </Alert>
            )}
            {values.name && values.url && (
                <Box sx={{ mb: 2, p: 2, bgcolor: 'action.hover', border: 1, borderColor: 'divider', borderRadius: 1 }}>
                    <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mb: 0.5 }}>
                        {t('thirdPartyRepos.pkgRepoIdentifier', 'Repository Name')}:
                    </Typography>
                    <Typography variant="body2" sx={{ color: 'text.primary', fontFamily: 'monospace', fontWeight: 500 }}>
                        {values.name}
                    </Typography>
                    <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mt: 1, mb: 0.5 }}>
                        {t('thirdPartyRepos.urlLabel', 'URL')}:
                    </Typography>
                    <Typography variant="body2" sx={{ color: 'text.primary', fontFamily: 'monospace', fontWeight: 500, wordBreak: 'break-all' }}>
                        {values.url}
                    </Typography>
                </Box>
            )}
        </>
    );
};

export default FreeBsdRepoFields;
