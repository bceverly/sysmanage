// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Release upgrade by host (ROADMAP 28.16, G24): every host with the method
// its agent reports, an Upgrade action disabled with the reason when it
// cannot run, and the agent's result for the newest job.

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
    Alert,
    Button,
    MenuItem,
    Paper,
    Select,
    Table,
    TableBody,
    TableCell,
    TableContainer,
    TableHead,
    TableRow,
    TextField,
    Typography,
} from '@mui/material';

import AbilityTooltip from './AbilityTooltip';
import { ReleaseUpgradeHost, updatesService } from '../Services/updates';
import { apiErrorText } from '../utils/apiErrorText';
import {
    releaseUpgradeMethodLabel,
    releaseUpgradeReason,
    releaseUpgradeStatusText,
} from '../utils/releaseUpgrade';

/** The methods whose agent or update scan names every newer release it
 *  sees: Ubuntu's release-upgrade announcement, openbsd.org (agent
 *  3.16.1.22 and later) and macOS's software update list.  Elsewhere (leapp,
 *  Windows feature updates) the tool finds its own target and an empty list
 *  says nothing. */
const REPORTS_NEWER = new Set(['do-release-upgrade', 'openbsd-sysupgrade', 'macos-startosinstall']);

/** Nothing newer is offered to the host, so it is not shown as an upgrade to
 *  start (production, 2026-12-20: every current Ubuntu host had an active
 *  Upgrade button). */
const nothingOffered = (row: ReleaseUpgradeHost): boolean =>
    row.eligible && REPORTS_NEWER.has(row.method ?? '') && row.targets.length === 0;

interface TargetFieldProps {
    row: ReleaseUpgradeHost;
    value: string;
    onChange: (value: string) => void;
}

const TargetField: React.FC<TargetFieldProps> = ({ row, value, onChange }) => {
    const { t } = useTranslation();
    if (row.targets.length > 0) {
        return (
            <Select
                size="small"
                value={value || row.targets[0]}
                onChange={(event) => onChange(String(event.target.value))}
                inputProps={{ 'aria-label': t('releaseUpgrade.target', 'Upgrade to') }}
            >
                {row.targets.map((target) => (
                    <MenuItem key={target} value={target}>{target}</MenuItem>
                ))}
            </Select>
        );
    }
    if (row.needs_target) {
        return (
            <TextField
                size="small"
                value={value}
                onChange={(event) => onChange(event.target.value)}
                placeholder={t('releaseUpgrade.targetPlaceholder', 'Release, for example 14.3')}
                slotProps={{ htmlInput: { 'aria-label': t('releaseUpgrade.target', 'Upgrade to') } }}
            />
        );
    }
    if (nothingOffered(row)) {
        return <span>{t('releaseUpgrade.noneOffered', 'Up to date: no newer release is offered to this host')}</span>;
    }
    return <span>{t('releaseUpgrade.latest', 'The newest release the host is offered')}</span>;
};


const JobCell: React.FC<{ row: ReleaseUpgradeHost }> = ({ row }) => {
    const { t } = useTranslation();
    if (!row.job) {
        return <span>{t('releaseUpgrade.noJob', 'Not upgraded from SysManage yet')}</span>;
    }
    return (
        <div>
            <div>
                {releaseUpgradeStatusText(t, row.job.status)}
                {row.job.to_version ? ` (${row.job.to_version})` : ''}
            </div>
            {row.job.error_message && (
                <Typography variant="caption" color="error" sx={{ whiteSpace: 'pre-wrap' }}>
                    {row.job.error_message}
                </Typography>
            )}
        </div>
    );
};

interface HostRowProps {
    row: ReleaseUpgradeHost;
    busy: boolean;
    onStart: (row: ReleaseUpgradeHost, target: string) => void;
}

const HostRow: React.FC<HostRowProps> = ({ row, busy, onStart }) => {
    const { t } = useTranslation();
    const [target, setTarget] = useState('');
    const reason = releaseUpgradeReason(t, row);
    const chosen = target || row.targets[0] || '';
    const missingTarget = row.eligible && row.needs_target && !chosen.trim();
    const inFlight = row.job?.status === 'pending' || row.job?.status === 'running';
    const upToDate = nothingOffered(row);
    let blocked: string | null = reason;
    if (!blocked && missingTarget) blocked = t('releaseUpgrade.chooseTarget', 'Choose the release to upgrade to');
    if (!blocked && upToDate) blocked = t('releaseUpgrade.noneOffered', 'Up to date: no newer release is offered to this host');
    const ability = { allowed: !blocked, reason: blocked };
    return (
        <TableRow>
            <TableCell>{row.fqdn}</TableCell>
            <TableCell>{`${row.os_name} ${row.current}`.trim()}</TableCell>
            <TableCell>{releaseUpgradeMethodLabel(t, row.method)}</TableCell>
            <TableCell>{row.eligible ? <TargetField row={row} value={target} onChange={setTarget} /> : reason}</TableCell>
            <TableCell><JobCell row={row} /></TableCell>
            <TableCell>
                <AbilityTooltip ability={ability}>
                    <Button
                        variant="contained"
                        size="small"
                        // Never broken mid-word in a narrow last column.
                        sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                        disabled={!ability.allowed || busy || inFlight}
                        onClick={() => onStart(row, chosen)}
                    >
                        {t('releaseUpgrade.start', 'Upgrade')}
                    </Button>
                </AbilityTooltip>
            </TableCell>
        </TableRow>
    );
};

const ReleaseUpgradeHosts: React.FC = () => {
    const { t } = useTranslation();
    const [rows, setRows] = useState<ReleaseUpgradeHost[]>([]);
    const [busyHost, setBusyHost] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);

    const load = useCallback(async () => {
        try {
            setRows(await updatesService.getReleaseUpgradeHosts());
        } catch (loadError) {
            setError(apiErrorText(loadError, t('releaseUpgrade.loadFailed', 'Release upgrade information could not be loaded')));
        }
    }, [t]);

    useEffect(() => {
        void load();
    }, [load]);

    const start = async (row: ReleaseUpgradeHost, target: string) => {
        setBusyHost(row.host_id);
        setError(null);
        try {
            await updatesService.startReleaseUpgrade(row.host_id, target || null);
            await load();
        } catch (startError) {
            setError(apiErrorText(startError, t('releaseUpgrade.startFailed', 'The release upgrade could not be started')));
        } finally {
            setBusyHost(null);
        }
    };

    return (
        <section className="updates__release-hosts">
            <h2>{t('releaseUpgrade.title', 'Release upgrade by host')}</h2>
            <Typography variant="body2" sx={{ mb: 1 }}>
                {t(
                    'releaseUpgrade.intro',
                    'Each host upgrades with the method its agent reports. A host that cannot upgrade says why.',
                )}
            </Typography>
            {error && <Alert severity="error" onClose={() => setError(null)} sx={{ mb: 2 }}>{error}</Alert>}
            <TableContainer component={Paper}>
                <Table size="small">
                    <TableHead>
                        <TableRow>
                            <TableCell>{t('releaseUpgrade.column.host', 'Host')}</TableCell>
                            <TableCell>{t('releaseUpgrade.column.os', 'Operating system')}</TableCell>
                            <TableCell>{t('releaseUpgrade.column.method', 'Upgrade method')}</TableCell>
                            <TableCell>{t('releaseUpgrade.column.target', 'Upgrade to')}</TableCell>
                            <TableCell>{t('releaseUpgrade.column.result', 'Last result')}</TableCell>
                            <TableCell>{t('releaseUpgrade.column.action', 'Action')}</TableCell>
                        </TableRow>
                    </TableHead>
                    <TableBody>
                        {rows.map((row) => (
                            <HostRow key={row.host_id} row={row} busy={busyHost === row.host_id} onStart={start} />
                        ))}
                    </TableBody>
                </Table>
            </TableContainer>
        </section>
    );
};

export default ReleaseUpgradeHosts;
