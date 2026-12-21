// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The OS Upgrades row of an Apple Silicon Mac (2026-12-20): "Set volume
// owner password" where the upgrade waits for one, and who set it where one
// is set.  The page reloads its rows after a change, so the Upgrade button
// appears once the password is in the vault.

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, Typography } from '@mui/material';

import { VolumeOwnerStatus } from '../Services/volumeOwner';
import VolumeOwnerDialog, { volumeOwnerSetLine } from './VolumeOwnerDialog';

export interface VolumeOwnerRow {
    host_id: string;
    fqdn: string;
    reason: string | null;
    volume_owner?: VolumeOwnerStatus | null;
}

/** The reasons this row's volume owner password can fix or explain. */
const VOLUME_OWNER_REASONS = new Set([
    'needs_volume_owner',
    'no_host_certificate',
    'host_certificate_expired',
    'host_certificate_not_agent_key',
]);

export const showsVolumeOwner = (row: VolumeOwnerRow): boolean =>
    Boolean(row.volume_owner) && (Boolean(row.volume_owner?.set) || VOLUME_OWNER_REASONS.has(row.reason ?? ''));

const VolumeOwnerRowAction: React.FC<{ row: VolumeOwnerRow; onChanged: () => void }> = ({ row, onChanged }) => {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    if (!showsVolumeOwner(row)) return null;
    const status = row.volume_owner ?? null;
    return (
        <div>
            {status?.set && <Typography variant="caption" component="div">{volumeOwnerSetLine(t, status)}</Typography>}
            <Button size="small" variant="outlined" sx={{ mt: 0.5, whiteSpace: 'nowrap' }} onClick={() => setOpen(true)}>
                {status?.set
                    ? t('volumeOwner.manage', 'Volume owner password')
                    : t('volumeOwner.setAction', 'Set volume owner password')}
            </Button>
            <VolumeOwnerDialog
                open={open}
                hostId={row.host_id}
                hostName={row.fqdn}
                status={status}
                onClose={() => setOpen(false)}
                onChanged={() => onChanged()}
            />
        </div>
    );
};

export default VolumeOwnerRowAction;
