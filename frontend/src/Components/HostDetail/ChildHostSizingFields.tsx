// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The Resources section of the create-child-host dialog (ROADMAP 28.32).
 *
 * Shows only the fields the hypervisor honors: vmm has no vCPU field (one
 * vCPU per guest), WSL has none at all and says why instead of pretending.
 * Overcommitting the parent's CPUs or memory is a warning; a disk larger than
 * free space the parent reliably reports is an error.
 */
import React from 'react';
import { Alert, Box, InputAdornment, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';

import { mibToGibText, type SizingChecks, type SizingFieldCheck } from './childHostSizing';
import type { ChildHostFormData, ChildHostSizing } from './hostDetailTypes';

interface ChildHostSizingFieldsProps {
    childType: string;
    sizing: ChildHostSizing | null;
    checks: SizingChecks;
    formData: ChildHostFormData;
    setFormData: React.Dispatch<React.SetStateAction<ChildHostFormData>>;
    disabled: boolean;
}

// A unit symbol, the same in every language.
const GIB_UNIT = 'GiB';

const helper = (check: SizingFieldCheck | undefined, fallback: string): string =>
    check?.error ?? check?.warning ?? fallback;

const ChildHostSizingFields: React.FC<ChildHostSizingFieldsProps> = ({
    childType,
    sizing,
    checks,
    formData,
    setFormData,
    disabled,
}) => {
    const { t } = useTranslation();

    if (childType === 'wsl') {
        return (
            <Alert severity="info" sx={{ mb: 2 }} data-testid="child-sizing-wsl-note">
                {t(
                    'hostDetail.childHostSizingWslNote',
                    'WSL distributions share one virtual machine. Its processors and memory are set for the whole parent host (per Windows user) in .wslconfig, and WSL virtual disks grow on demand, so they cannot be set per distribution here.',
                )}
            </Alert>
        );
    }
    if (!sizing || !(sizing.supported.cpus || sizing.supported.memory || sizing.supported.disk)) {
        return null;
    }

    const { host } = sizing;
    const optionalHint = sizing.optional
        ? ` ${t('hostDetail.childHostSizingNoLimit', 'Leave empty for no limit.')}`
        : '';
    const cpusHint = host.cpus != null
        ? t('hostDetail.childHostSizingHostCpus', 'Parent host: {{cpus}} logical CPUs.', { cpus: host.cpus })
        : t('hostDetail.childHostSizingHostCpusUnknown', 'The parent host has not reported its CPU count.');
    const memoryHint = host.memory_mb != null
        ? t('hostDetail.childHostSizingHostMemory', 'Parent host: {{memory}} GiB.', { memory: mibToGibText(host.memory_mb) })
        : t('hostDetail.childHostSizingHostMemoryUnknown', 'The parent host has not reported its memory.');
    let diskHint = t(
        'hostDetail.childHostSizingHostDiskUnknown',
        'This hypervisor keeps its disks in a configurable location, so the size is not checked against free space.',
    );
    if (host.disk_free_reliable && host.disk_free_gb != null) {
        diskHint = t('hostDetail.childHostSizingHostDisk', 'Free on the parent host: {{free}} GiB at {{path}}.', {
            free: host.disk_free_gb,
            path: host.disk_path,
        });
    } else if (host.disk_path) {
        diskHint = t(
            'hostDetail.childHostSizingHostDiskNotReported',
            'The parent host has not reported free space for {{path}}, so the size is not checked against it.',
            { path: host.disk_path },
        );
    }
    const lxdDiskHint = childType === 'lxd'
        ? ` ${t('hostDetail.childHostSizingLxdPool', 'Needs a storage pool that can enforce quotas (zfs, btrfs, lvm or ceph).')}`
        : '';
    const gib = <InputAdornment position="end">{GIB_UNIT}</InputAdornment>;

    return (
        <Box sx={{ mb: 2 }} data-testid="child-sizing-fields">
            <Typography variant="subtitle2" sx={{ mb: 1 }}>
                {t('hostDetail.childHostSizingTitle', 'Resources')}
            </Typography>
            {sizing.supported.cpus && (
                <TextField
                    fullWidth
                    type="number"
                    label={t('hostDetail.childHostSizingCpusLabel', 'Virtual CPUs')}
                    value={formData.cpus ?? ''}
                    onChange={(e) => {
                        const value = e.target.value;
                        setFormData((prev) => ({ ...prev, cpus: value }));
                    }}
                    disabled={disabled}
                    error={Boolean(checks.cpus?.error)}
                    color={checks.cpus?.warning ? 'warning' : undefined}
                    helperText={helper(checks.cpus, cpusHint + optionalHint)}
                    slotProps={{ htmlInput: { min: 1, step: 1, 'data-testid': 'child-sizing-cpus' } }}
                    sx={{ mb: 2 }}
                />
            )}
            {!sizing.supported.cpus && childType === 'vmm' && (
                <Typography variant="caption" color="textSecondary" sx={{ display: 'block', mb: 2 }}>
                    {t('hostDetail.childHostSizingVmmOneCpu', 'OpenBSD vmm gives every virtual machine one vCPU.')}
                </Typography>
            )}
            {sizing.supported.memory && (
                <TextField
                    fullWidth
                    type="number"
                    label={t('hostDetail.childHostSizingMemoryLabel', 'Memory (GiB)')}
                    value={formData.memoryGib ?? ''}
                    onChange={(e) => {
                        const value = e.target.value;
                        setFormData((prev) => ({ ...prev, memoryGib: value }));
                    }}
                    disabled={disabled}
                    error={Boolean(checks.memory?.error)}
                    color={checks.memory?.warning ? 'warning' : undefined}
                    helperText={helper(checks.memory, memoryHint + optionalHint)}
                    slotProps={{
                        input: { endAdornment: gib },
                        htmlInput: { min: 0, step: 0.5, 'data-testid': 'child-sizing-memory' },
                    }}
                    sx={{ mb: 2 }}
                />
            )}
            {sizing.supported.disk && (
                <TextField
                    fullWidth
                    type="number"
                    label={t('hostDetail.childHostSizingDiskLabel', 'Disk (GiB)')}
                    value={formData.diskGib ?? ''}
                    onChange={(e) => {
                        const value = e.target.value;
                        setFormData((prev) => ({ ...prev, diskGib: value }));
                    }}
                    disabled={disabled}
                    error={Boolean(checks.disk?.error)}
                    helperText={helper(checks.disk, diskHint + optionalHint + lxdDiskHint)}
                    slotProps={{
                        input: { endAdornment: gib },
                        htmlInput: { min: 1, step: 1, 'data-testid': 'child-sizing-disk' },
                    }}
                    sx={{ mb: 2 }}
                />
            )}
        </Box>
    );
};

export default ChildHostSizingFields;
