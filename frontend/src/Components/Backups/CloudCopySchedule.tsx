// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The cloud copy's rolling fulls and coverage (2026-12-20).
 *
 * - ``ScheduleLines``: on the Cloud copy card, the full interval (automatic
 *   30, 60 or 90 days, and why), the first copy still to send, whether a
 *   full cycle fits, and the monthly cost.
 * - ``coverageText``: what a storage host keeps that is backed up nowhere
 *   else, for the target card, the Cloud copy card and the host's page.
 * - ``IntervalField``: the settings' "Full copies" choice: Automatic (with
 *   its suggestion), 30, 60, 90 or another number of days.
 */

import React from 'react';
import { MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import type { CloudCopy, CloudCopySettings } from '../../Services/backupCloudCopy';
import type { OffsiteCoverage, OffsiteGap } from '../../Services/backups';
import type { AttentionItem } from './AttentionCard';
import { formatBytes } from './backupLabels';

const MAX_NAMES = 6;
const BANDS = [30, 60, 90];

const rateText = (bps: number): string => `${formatBytes(bps)}/s`;

const names = (gaps: OffsiteGap[] | undefined): string => {
    const all = (gaps ?? []).map(g => g.name);
    return all.length > MAX_NAMES ? `${all.slice(0, MAX_NAMES).join(', ')}, ...` : all.join(', ');
};

const total = (gaps: OffsiteGap[] | undefined): number => (gaps ?? []).reduce((sum, g) => sum + g.bytes, 0);

/** The words for one off-site coverage code (see backup_offsite_coverage). */
export const coverageText = (t: TFunction, code: string, detail: OffsiteCoverage | null | undefined): string => {
    switch (code) {
        case 'offsite_missing':
            return t('backups.warning.offsiteMissing',
                'Not backed up anywhere else: the backups on this storage host and its data pools ({{pools}}) have no off-site copy. Set up the cloud copy, or copy the backups to another storage host.',
                { pools: (detail?.pools ?? []).join(', ') || '-' });
        case 'offsite_frozen':
            return t('backups.warning.offsiteFrozen',
                'The cloud copy no longer runs without Professional+: new data on the storage host is backed up nowhere else. Everything already in the bucket can still be restored.');
        case 'offsite_uncovered':
            return t('backups.warning.offsiteUncovered',
                'Not backed up anywhere: {{names}} ({{size}}) on the storage host are not in the cloud copy.',
                { names: names(detail?.uncovered), size: formatBytes(total(detail?.uncovered)) });
        case 'offsite_first_copy':
            return t('backups.warning.offsiteFirstCopy',
                'The cloud copy is still sending its first full of {{names}} ({{size}}), a night at a time; until it is done they are backed up nowhere else.',
                { names: names(detail?.first_copy), size: formatBytes(total(detail?.first_copy)) });
        default:
            return code;
    }
};

/** The Cloud copy card's attention items for a copy's coverage. */
export const coverageAttention = (t: TFunction, copy: CloudCopy, where: string): AttentionItem[] => {
    const found = copy.coverage;
    if (!found) return [];
    const items: AttentionItem[] = [];
    if (found.uncovered?.length) {
        const left = found.uncovered.filter(g => g.reason === 'excluded');
        const unsent = found.uncovered.filter(g => g.reason !== 'excluded');
        if (left.length) {
            items.push({ key: `${copy.id}-uncovered`, severity: 'error', text: where + t('backups.cloudCopy.coverage.excluded',
                'Not backed up anywhere: {{names}} ({{size}}) are in Datasets to leave out. Take them off that list, or they are lost with this storage host.',
                { names: names(left), size: formatBytes(total(left)) }) });
        }
        if (unsent.length) {
            items.push({ key: `${copy.id}-unsent`, severity: 'error', text: where + t('backups.cloudCopy.coverage.notSent',
                'Not backed up anywhere: {{names}} ({{size}}). The storage host\'s data pools go to the cloud copy with the current Professional+ backup engine.',
                { names: names(unsent), size: formatBytes(total(unsent)) }) });
        }
    }
    if (found.first_copy?.length) {
        items.push({ key: `${copy.id}-first`, severity: 'warning', text: where + coverageText(t, 'offsite_first_copy', found) });
    }
    return items;
};

/** The interval, the first copy, the cycle and the cost (Professional+). */
export const ScheduleLines: React.FC<{ copy: CloudCopy }> = ({ copy }) => {
    const { t } = useTranslation();
    const plan = copy.schedule;
    if (!plan) return null;
    const auto = plan.auto;
    const rate = rateText(plan.rate_bps) + (plan.measured ? '' : ` ${t('backups.cloudCopy.schedule.assumed', '(assumed until an upload is measured)')}`);
    const interval = plan.automatic
        ? t('backups.cloudCopy.schedule.auto', 'Full every {{days}} days (automatic): {{size}} at {{rate}} needs about {{hours}} h a night.', {
            days: plan.interval_days, size: formatBytes(plan.total_bytes), rate, hours: auto?.hours_per_night ?? plan.steady_hours_per_night,
        })
        : t('backups.cloudCopy.schedule.manual', 'Full every {{days}} days (set by hand; automatic would choose {{auto}} days).', {
            days: plan.interval_days, auto: auto?.days ?? '-',
        });
    return (
        <Stack spacing={0.25}>
            <Typography variant="body2">{interval}</Typography>
            {auto && !auto.fits && (
                <Typography variant="body2" sx={{ color: 'warning.main' }}>
                    {t('backups.cloudCopy.schedule.noFit', 'Even with 90 days, the fulls need {{percent}}% of the shortest night: raise the upload cap or leave data out.', {
                        percent: auto.load_percent ?? '-',
                    })}
                </Typography>
            )}
            {plan.first_copy_bytes > 0 && (
                <Typography variant="body2">
                    {t('backups.cloudCopy.schedule.firstCopy', 'First copy still to send: {{size}} (nights needed at this rate: {{nights}}).', {
                        size: formatBytes(plan.first_copy_bytes), nights: plan.first_copy_nights,
                    })}
                </Typography>
            )}
            {plan.cycle_too_slow && (
                <Typography variant="body2" sx={{ color: 'warning.main' }}>
                    {t('backups.cloudCopy.schedule.slow', 'A full of everything needs {{nights}} nights at {{rate}}, more than half of the full interval ({{days}} days).', {
                        nights: plan.cycle_nights, rate: rateText(plan.rate_bps), days: plan.interval_days,
                    })}
                </Typography>
            )}
            {plan.late.length > 0 && (
                <Typography variant="body2" sx={{ color: 'warning.main' }}>
                    {t('backups.cloudCopy.schedule.late', 'Full overdue, so the newest restore points expire early: {{names}}', {
                        names: plan.late.join(', '),
                    })}
                </Typography>
            )}
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                {t('backups.cloudCopy.schedule.cost', 'Monthly cost estimate: about {{first}} in the first year, {{steady}} once every yearly copy is kept.', {
                    first: '$' + plan.monthly_usd_first_year.toFixed(2), steady: '$' + plan.monthly_usd_steady.toFixed(2),
                })}
            </Typography>
        </Stack>
    );
};

type Choice = 'auto' | '30' | '60' | '90' | 'other';

const choiceOf = (value: CloudCopySettings['full_every_days']): Choice => {
    if (value === 'auto' || value === undefined) return 'auto';
    return BANDS.includes(value) ? (String(value) as Choice) : 'other';
};

/** "Full copies": Automatic (the suggestion shown), a band, or a number. */
export const IntervalField: React.FC<{
    settings: CloudCopySettings;
    suggested?: number;
    onChange: (next: Pick<CloudCopySettings, 'full_every_days' | 'full_every_manual'>) => void;
}> = ({ settings, suggested, onChange }) => {
    const { t } = useTranslation();
    const choice = choiceOf(settings.full_every_days);
    const pick = (next: Choice) => {
        if (next === 'auto') onChange({ full_every_days: 'auto', full_every_manual: false });
        else if (next === 'other') onChange({ full_every_days: 45, full_every_manual: true });
        else onChange({ full_every_days: Number(next), full_every_manual: true });
    };
    return (
        <Stack spacing={1}>
            <TextField select label={t('backups.cloudCopy.interval.label', 'Full copies')} value={choice}
                       onChange={e => pick(e.target.value as Choice)}
                       helperText={choice === 'auto' ? undefined : t('backups.cloudCopy.interval.suggested', 'Automatic would choose {{days}} days.', { days: suggested ?? 90 })}>
                <MenuItem value="auto">
                    {suggested
                        ? t('backups.cloudCopy.interval.autoNow', 'Automatic ({{days}} days now)', { days: suggested })
                        : t('backups.cloudCopy.interval.auto', 'Automatic (30, 60 or 90 days)')}
                </MenuItem>
                {BANDS.map(days => (
                    <MenuItem key={days} value={String(days)}>{t('backups.cloudCopy.interval.every', 'Every {{days}} days', { days })}</MenuItem>
                ))}
                <MenuItem value="other">{t('backups.cloudCopy.interval.other', 'Another number of days')}</MenuItem>
            </TextField>
            {choice === 'other' && (
                <TextField type="number" label={t('backups.cloudCopy.fullEvery', 'A full copy every (days)')}
                           value={settings.full_every_days}
                           onChange={e => onChange({ full_every_days: Number(e.target.value), full_every_manual: true })} />
            )}
        </Stack>
    );
};
