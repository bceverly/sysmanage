// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Purge old devices (Unmanaged tab) or old sweeps (Sweeps tab) by hand
// (2026-12-13, Bryan): how many days old, from the retention window -- past
// it the nightly tick forgets them anyway -- down to 0, which purges them all.

import React, { useState } from 'react';
import {
    Alert,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    FormControl,
    InputLabel,
    MenuItem,
    Select,
    Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

const STEPS = [365, 180, 90, 60, 30, 14, 7, 3, 1];

/** The choices: the retention window, the usual steps under it, then 0. */
export const purgeChoices = (limit: number): number[] =>
    Array.from(new Set([limit, ...STEPS.filter(d => d < limit), 0]));

export type PurgeKind = 'devices' | 'sweeps';

interface Props {
    open: boolean;
    kind: PurgeKind;
    limit: number;
    onClose: () => void;
    onPurge: (days: number) => Promise<number>;
}

const PurgeDialog: React.FC<Props> = ({ open, kind, limit, onClose, onPurge }) => {
    const { t } = useTranslation();
    const choices = purgeChoices(limit);
    const [days, setDays] = useState<number>(choices[0]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState(false);

    const label = (d: number) => (d === 0
        ? t('assetDiscovery.purge.all', 'Any age (purge them all)')
        : t('assetDiscovery.policy.days', '{{count}} days', { count: d }));

    const submit = async () => {
        setBusy(true);
        setError(false);
        try {
            await onPurge(days);
            onClose();
        } catch {
            setError(true);
        } finally {
            setBusy(false);
        }
    };

    return (
        <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
            <DialogTitle>
                {kind === 'devices'
                    ? t('assetDiscovery.purge.devicesTitle', 'Purge old devices')
                    : t('assetDiscovery.purge.sweepsTitle', 'Purge old sweeps')}
            </DialogTitle>
            <DialogContent>
                <Typography variant="body2" sx={{ mb: 2 }}>
                    {kind === 'devices'
                        ? t('assetDiscovery.purge.devicesIntro', 'Unmanaged devices not seen for this long are forgotten now. Managed and known-and-fine devices are kept, and a forgotten device that comes back is listed again.')
                        : t('assetDiscovery.purge.sweepsIntro', 'Finished sweeps requested this long ago are deleted from the history. A sweep still waiting for its agent is kept.')}
                </Typography>
                <FormControl fullWidth size="small">
                    <InputLabel id="purge-days">{t('assetDiscovery.purge.olderThan', 'Older than')}</InputLabel>
                    <Select labelId="purge-days" value={days} label={t('assetDiscovery.purge.olderThan', 'Older than')}
                        onChange={e => setDays(Number(e.target.value))}>
                        {choices.map(d => <MenuItem key={d} value={d}>{label(d)}</MenuItem>)}
                    </Select>
                </FormControl>
                {error && <Alert severity="error" sx={{ mt: 2 }}>{t('assetDiscovery.purge.error', 'The purge failed. Nothing was deleted.')}</Alert>}
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
                <Button variant="contained" color="error" disabled={busy} onClick={submit}>
                    {t('assetDiscovery.purge.confirm', 'Purge')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

export default PurgeDialog;
