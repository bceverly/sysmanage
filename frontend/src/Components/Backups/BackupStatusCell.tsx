// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A Backups row's status (Phase 24): one chip and at most ONE line under it,
// the most important thing to know, with the long story in a tooltip.  The
// cell used to stack a chip, a reason, an error and two buttons (Bryan,
// 2026-10-31); the buttons are now the row's actions.  A storage host's
// cell says which jobs are using its storage now.

import React from 'react';
import { Chip, CircularProgress, LinearProgress, Stack, Tooltip, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import type { BackupHost, BackupProgress, BackupRun } from '../../Services/backups';
import {
    actionLabel,
    formatBytes,
    formatCount,
    heldNote,
    reachLabel,
    reachMessage,
    reasonLabel,
    statusColor,
    statusLabel,
    unreachable,
    skippedOf,
    unreadableOf,
} from './backupLabels';
import { blockerLabel, equipFailureLabel } from './EquipForBackup';
import { FirstFitCaption } from './BackupFirstFit';
import { VerificationCaption, verificationText } from './VerificationStatus';
import { NetworkMountsIcon } from './NetworkMountsNote';

const ONE_LINE = { whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 320 } as const;

/** A caption on one line; the full text (and more) on hover. */
const Line: React.FC<{ text: string; tip?: string; color: string; busy?: boolean }> = ({ text, tip, color, busy }) => (
    <Tooltip title={tip ?? text} placement="bottom-start">
        <Stack direction="row" spacing={0.75} sx={{ alignItems: 'center', mt: 0.5 }}>
            {busy && <CircularProgress size={12} />}
            <Typography variant="caption" color={color} sx={ONE_LINE}>{text}</Typography>
        </Stack>
    </Tooltip>
);

/** How far a reading job has got, 0-100, when restate knows the total and
 *  the count is within it (a verification's first phase reads more than the
 *  total it reports later); else null. */
export const progressPercent = (progress: BackupProgress | null | undefined): number | null => {
    const total = progress?.total_bytes ?? 0;
    const read = progress?.read_bytes ?? 0;
    if (total <= 0 || read > total) return null;
    return Math.floor((read * 100) / total);
};

const progressText = (t: TFunction, run: BackupRun): string => {
    const progress = run.progress;
    // A capture's row already says Running; any other job says which it is
    // (a verification read as nothing at all, production 2026-12-19).
    const job = run.action === 'capture' ? null : actionLabel(t, run.action);
    if (!progress) {
        return job
            ? t('backups.hosts.queuedJob', '{{job}}: queued', { job })
            : t('backups.run.queued', 'Queued');
    }
    const values = {
        job,
        paths: formatCount(progress.paths),
        size: formatBytes(progress.read_bytes ?? 0),
        total: formatBytes(progress.total_bytes ?? 0),
    };
    if (progressPercent(progress) !== null) {
        return job
            ? t('backups.hosts.progressJobOf', '{{job}}: {{paths}} paths, {{size}} of {{total}} read', values)
            : t('backups.hosts.progressOf', '{{paths}} paths, {{size}} of {{total}} read', values);
    }
    return job
        ? t('backups.hosts.progressJob', '{{job}}: {{paths}} paths, {{size}} read', values)
        : t('backups.hosts.progress', '{{paths}} paths, {{size}} read', values);
};

/** A queued or running job: a bar (filling, when restate knows the total)
 *  and one line naming the job and how far it has got. */
export const RunProgress: React.FC<{ run: BackupRun }> = ({ run }) => {
    const { t } = useTranslation();
    const percent = progressPercent(run.progress);
    return (
        <Tooltip title={run.progress?.phase ?? ''}>
            <Stack spacing={0.5} sx={{ mt: 0.75, width: 220 }} data-testid="backup-run-progress">
                {percent === null
                    ? <LinearProgress />
                    : <LinearProgress variant="determinate" value={percent} />}
                <Typography
                    variant="caption"
                    sx={[{
                        color: "text.secondary"
                    }, ...(Array.isArray(ONE_LINE) ? ONE_LINE : [ONE_LINE])]}>
                    {progressText(t, run)}
                </Typography>
            </Stack>
        </Tooltip>
    );
};

/** The one line under a not-equipped host's chip: installing, the failed
 *  install, or what to do about it. */
const equipLine = (t: TFunction, row: BackupHost): React.ReactElement | null => {
    const equip = row.equip;
    if (equip?.status === 'running') {
        const text = equip.held
            ? t('backups.equip.held', "Waiting for this host's maintenance window to install restate")
            : t('backups.equip.running', 'Equipping: installing restate...');
        return <Line text={text} color="text.secondary" busy />;
    }
    const reason = row.reason ? reasonLabel(t, row.reason) : '';
    if (equip?.status === 'failed') {
        const failed = t('backups.equip.failed', 'Equip for backup failed: {{why}}', {
            why: equipFailureLabel(t, equip.reason),
        });
        return <Line text={equipFailureLabel(t, equip.reason)} color="error"
            tip={[failed, reason, equip.detail].filter(Boolean).join('\n')} />;
    }
    // When Equip cannot do it, say what will (build restate by hand, upgrade
    // the agent) rather than only what is missing.
    const blocked = blockerLabel(t, row.equip_blocker);
    if (blocked) return <Line text={blocked} tip={[reason, blocked].filter(Boolean).join('\n')} color="text.secondary" />;
    return reason ? <Line text={reason} color="warning.main" /> : null;
};

const detailLine = (t: TFunction, row: BackupHost): React.ReactElement | null => {
    if (row.running) return <RunProgress run={row.running} />;
    if (row.reach && unreachable(row)) {
        return <Line text={reachLabel(t)} tip={reachMessage(t, row.reach)} color="warning.main" />;
    }
    if (!row.equipped) return equipLine(t, row);
    if (row.capture_requested) return <Line text={t('backups.hosts.waiting', 'Waiting for a free slot')} color="text.secondary" />;
    const held = heldNote(t, row);
    if (held) return <Line text={held} color="text.secondary" />;
    // A failed full-read pass outranks files a capture could not read: the
    // repository itself may not restore (it hid behind that line, 2026-12-19).
    // One a restart cut short says it runs again soon, so it does not read
    // as broken either (2026-12-20).
    const verification = row.verification;
    if (verification?.state === 'failed' || verification?.state === 'interrupted') {
        const text = `${t('backups.verify.title', 'Full-read verification')}: ${verificationText(t, verification)}`;
        const color = verification.state === 'failed' ? 'error' : 'text.secondary';
        return <Line text={text} tip={[text, verification.last_message].filter(Boolean).join('\n')} color={color} />;
    }
    const skipped = unreadableOf(row.last_good_capture);
    if (skipped) {
        return <Line text={t('backups.hosts.unreadable', 'Files not read: {{n}}', { n: formatCount(skipped.count) })}
            tip={skipped.first.join('\n')} color="warning.main" />;
    }
    const passed = skippedOf(row.last_good_capture);
    if (passed) {
        // Skipped on purpose, so not a warning: the capture is complete.
        const parts = [
            passed.cloudOnly > 0 && t('backups.hosts.cloudOnlySkipped', 'Cloud-only files skipped: {{n}}', { n: formatCount(passed.cloudOnly) }),
            passed.protectedPaths > 0 && t('backups.hosts.protectedSkipped', 'Protected files skipped: {{n}}', { n: formatCount(passed.protectedPaths) }),
        ].filter(Boolean);
        return <Line text={parts.join(' · ')} tip={passed.tip.join('\n')} color="text.secondary" />;
    }
    return null;
};

/** Under a storage host's chip: the jobs running against its storage now,
 *  which restarting it would cut short. */
const StorageJobsLine: React.FC<{ jobs?: BackupHost[] }> = ({ jobs }) => {
    const { t } = useTranslation();
    if (!jobs || jobs.length === 0) return null;
    const text = t('backups.hosts.storageInUse', 'Jobs using this storage now: {{n}}', { n: jobs.length });
    const tip = jobs.map(host => `${host.fqdn}: ${actionLabel(t, host.running?.action ?? '')}`).join('\n');
    return <Line text={text} tip={[text, tip].join('\n')} color="text.secondary" busy />;
};

const BackupStatusCell: React.FC<{ row: BackupHost; storageHost: boolean; storageJobs?: BackupHost[] }> = ({
    row, storageHost, storageJobs,
}) => {
    const { t } = useTranslation();
    if (storageHost) {
        return (
            <>
                <Chip size="small" variant="outlined" label={t('backups.target.storageHost', 'Storage host')} />
                <StorageJobsLine jobs={storageJobs} />
            </>
        );
    }
    const detail = detailLine(t, row);
    return (
        <>
            <Stack direction="row" sx={{ alignItems: 'center' }}>
                <Chip size="small" color={statusColor(row.status)} label={statusLabel(t, row.status)} />
                <NetworkMountsIcon mounts={row.policy?.network_mounts} />
            </Stack>
            {detail ?? (
                // Nothing more urgent: the first-fit warning, else verification's.
                <Stack sx={{ '& > *': ONE_LINE }}>
                    {row.first_fit && !row.first_fit.fits
                        ? <FirstFitCaption fit={row.first_fit} />
                        : <VerificationCaption verification={row.verification} />}
                </Stack>
            )}
        </>
    );
};

export default BackupStatusCell;
