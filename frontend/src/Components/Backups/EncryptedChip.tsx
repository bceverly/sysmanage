// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { Chip, Tooltip } from '@mui/material';
import { useTranslation } from 'react-i18next';

/** The host card's "Encrypted" chip, naming the kind of key new captures
 *  are sealed to: post-quantum (ML-KEM-1024 + X448) or OpenPGP (RSA, moved
 *  to a post-quantum key by the next rotation once every machine can). */
const EncryptedChip: React.FC<{ kind?: 'post-quantum' | 'openpgp' | null }> = ({ kind }) => {
    const { t } = useTranslation();
    if (kind === 'post-quantum') {
        return (
            <Tooltip title={t('backups.card.encryptedPostQuantumTip',
                'New backups are sealed to an ML-KEM-1024 + X448 key, which a quantum computer cannot break.')}>
                <Chip size="small" variant="outlined" color="success" data-testid="backup-encrypted-chip"
                    label={t('backups.card.encryptedPostQuantum', 'Encrypted, post-quantum')} />
            </Tooltip>
        );
    }
    const chip = (
        <Chip size="small" variant="outlined" data-testid="backup-encrypted-chip"
            label={t('backups.card.encrypted', 'Encrypted')} />
    );
    if (kind !== 'openpgp') {
        return chip;
    }
    return (
        <Tooltip title={t('backups.card.encryptedOpenpgpTip',
            'New backups are sealed to an RSA key. The next key rotation moves them to a post-quantum key once this host, its storage host and restate-proxy all run restate 5.1 or later.')}>
            {chip}
        </Tooltip>
    );
};

export default EncryptedChip;
