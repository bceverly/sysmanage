// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { useNavigate } from "react-router";
import React, { useEffect, useState, useCallback } from 'react';
import Stack from '@mui/material/Stack';
import { Gauge, gaugeClasses } from '@mui/x-charts/Gauge';
import Box from '@mui/material/Box';
import { useTranslation } from 'react-i18next';
import { Typography, Grid, Skeleton, CircularProgress, IconButton } from "@mui/material";
import { Settings as SettingsIcon } from '@mui/icons-material';
import { AxiosResponse } from 'axios';

import { doGetHostsSummary, HostsSummary } from '../Services/hosts'
import { useVisiblePolling } from '../hooks/useVisiblePolling';
import { updatesService, UpdateStatsSummary } from '../Services/updates';
import { autoUpdatesService } from '../Services/autoUpdates';
import type { AutoUpdateSettings } from '../Services/autoUpdates';

type AutoUpdateCounts = NonNullable<AutoUpdateSettings['counts']>;
import axiosInstance from '../Services/api';
import { getFleetSummary, FleetSummary } from '../Services/timeSync';
import { getHardwareSummary, HardwareSummary, needingAttention } from '../Services/hardwareHealth';
import { getBackupSummary, BackupSummary } from '../Services/backups';
import { backupSummaryLevel } from '../Components/Backups/backupLabels';
import { getCloudSummary, CloudSummary } from '../Services/cloudBackup';
import { attentionCount, dashboardNote } from '../Components/CloudBackup/cloudBackupLabels';
import DashboardSettingsDialog from '../Components/DashboardSettingsDialog';
import PackageManagerRepairNotice from '../Components/PackageManagerRepairNotice';
import DiskSpaceNotice from '../Components/DiskSpaceNotice';

interface DashboardCardProps {
    title: string;
    value: number;
    maxValue: number;
    color: string;
    onClick: () => void;
    loading?: boolean;
    /** A one-line warning under the gauge (the backups card's break-glass note). */
    note?: string | null;
}

// Color constants
const COLOR_GREEN = '#52b202';
const COLOR_YELLOW = '#ff9800';
const COLOR_RED = '#ff1744';

// Helper function to determine host status color based on approved hosts
const getHostStatusColor = (summary: HostsSummary): string => {
    if (summary.approved === 0) {
        return COLOR_GREEN;
    }
    if (summary.approved_down === summary.approved) {
        return COLOR_RED; // All approved hosts are down
    }
    if (summary.approved_up > 0 && summary.approved_down > 0) {
        return COLOR_YELLOW; // Mixed up/down
    }
    return COLOR_GREEN; // All approved hosts are up
};

const getCoverageColor = (coveragePercentage: number): string => {
    if (coveragePercentage >= 80) {
        return COLOR_GREEN;
    }
    if (coveragePercentage >= 50) {
        return COLOR_YELLOW;
    }
    return COLOR_RED;
};

// Phase 23.3: red if any clock is critical, yellow if any is at warning.
const getClockColor = (summary: FleetSummary): string => {
    if (summary.counts.critical) {
        return COLOR_RED;
    }
    return summary.counts.warning ? COLOR_YELLOW : COLOR_GREEN;
};

const getHardwareColor = (summary: HardwareSummary): string => {
    if (summary.counts.failed) {
        return COLOR_RED;
    }
    return summary.counts.warning ? COLOR_YELLOW : COLOR_GREEN;
};

// Phase 24: the level comes from backupSummaryLevel (backupLabels.ts).
// 26.5: a halted rollout needs someone; one in progress is worth a look.
function rolloutColor(r: { running: number; halted: number }): string {
    if (r.halted > 0) return COLOR_RED;
    return r.running > 0 ? COLOR_YELLOW : COLOR_GREEN;
}

const BACKUP_COLORS = { error: COLOR_RED, warning: COLOR_YELLOW, ok: COLOR_GREEN } as const;
const getBackupColor = (summary: BackupSummary): string => BACKUP_COLORS[backupSummaryLevel(summary)];

// The card is 250 px tall inside its padding: a two-line title (about 52 px
// with its margin) leaves room for a 170 px gauge, or 130 px beside a note of
// up to two lines.
const GAUGE_HEIGHT = 170;
const GAUGE_HEIGHT_WITH_NOTE = 130;

// The first load shows one spinner for the whole card area and draws the
// grid only once every card's data is in, so the cards (the Pro+ ones too)
// appear together instead of popping in one by one.  A fetch that never
// returns must not hold the page: after this long the grid is drawn anyway,
// the cards still waiting in their own loading state.
export const FIRST_LOAD_TIMEOUT_MS = 10000;

const DashboardCard: React.FC<DashboardCardProps> = ({
    title,
    value,
    maxValue,
    color,
    onClick,
    loading = false,
    note = null,
}) => (
    <Box
        onClick={loading ? undefined : onClick}
        sx={{
            height: 250,
            width: 250,
            border: '1px solid white',
            borderRadius: 3,
            cursor: loading ? 'default' : 'pointer',

            '&:hover': loading ? {} : {
                backgroundColor: 'rgba(255, 255, 255, 0.1)',
                borderColor: '#90caf9',
            },

            transition: 'background-color 0.2s, border-color 0.2s',
            padding: 2
        }}>
        {/* A fixed two-line title area, so a long title (or a longer
            translation) never pushes the gauge out of the card: past two
            lines it ends in an ellipsis, with the whole title on hover. */}
        <Typography
            align="center"
            variant="h6"
            title={loading ? undefined : title}
            sx={{
                mb: 1,
                lineHeight: 1.3,
                height: `${2 * 1.3}em`,
                overflow: 'hidden',
                display: '-webkit-box',
                WebkitLineClamp: 2,
                WebkitBoxOrient: 'vertical',
                overflowWrap: 'anywhere',
            }}
        >
            {loading ? <Skeleton width="80%" /> : title}
        </Typography>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={{ xs: 1, md: 3 }} sx={{ alignItems: 'center' }}>
            {loading ? (
                <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', width: 200, height: GAUGE_HEIGHT }}>
                    <CircularProgress size={60} />
                </Box>
            ) : (
                <Gauge
                    width={200}
                    height={note ? GAUGE_HEIGHT_WITH_NOTE : GAUGE_HEIGHT}
                    value={value}
                    valueMin={0}
                    valueMax={maxValue}
                    sx={(_theme) => ({
                        [`& .${gaugeClasses.valueText}`]: {
                            fontSize: 40,
                        },
                        [`& .${gaugeClasses.valueArc}`]: {
                            fill: color,
                        },
                    })}
                />
            )}
        </Stack>
        {note && !loading && (
            <Typography
                align="center"
                variant="caption"
                component="div"
                title={note}
                sx={{
                    color: "warning.main",
                    overflow: 'hidden',
                    display: '-webkit-box',
                    WebkitLineClamp: 2,
                    WebkitBoxOrient: 'vertical',
                    overflowWrap: 'anywhere'
                }}>
                {note}
            </Typography>
        )}
    </Box>
);

const Dashboard = () => {
    const [hostsTotal, setHostsTotal] = useState<number>(0);
    const [hostStatusColor, setHostStatusColor] = useState<string>(COLOR_GREEN);
    const [hostsWithUpdates, setHostsWithUpdates] = useState<number>(0);
    const [updatesTotal, setUpdatesTotal] = useState<number>(0);
    const [updatesColor, setUpdatesColor] = useState<string>(COLOR_GREEN);
    const [securityUpdates, setSecurityUpdates] = useState<number>(0);
    const [securityColor, setSecurityColor] = useState<string>(COLOR_GREEN);
    const [rebootRequired, setRebootRequired] = useState<number>(0);
    const [rebootColor, setRebootColor] = useState<string>(COLOR_GREEN);
    const [antivirusCoverage, setAntivirusCoverage] = useState<number>(0);
    const [antivirusColor, setAntivirusColor] = useState<string>(COLOR_GREEN);
    const [otelCoverage, setOtelCoverage] = useState<number>(0);
    const [otelColor, setOtelColor] = useState<string>(COLOR_GREEN);
    const [clocksOut, setClocksOut] = useState<number>(0);
    const [clocksTotal, setClocksTotal] = useState<number>(0);
    const [clocksColor, setClocksColor] = useState<string>(COLOR_GREEN);
    const [hardwareOut, setHardwareOut] = useState<number>(0);
    const [hardwareTotal, setHardwareTotal] = useState<number>(0);
    const [hardwareColor, setHardwareColor] = useState<string>(COLOR_GREEN);
    const [backupsOut, setBackupsOut] = useState<number>(0);
    const [backupsTotal, setBackupsTotal] = useState<number>(0);
    const [backupsColor, setBackupsColor] = useState<string>(COLOR_GREEN);
    const [backupsEscrowStale, setBackupsEscrowStale] = useState<boolean>(false);
    const [serverUnprotected, setServerUnprotected] = useState<boolean>(false);
    // iCloud Photos to local (24.12): counted with the backups, one note line.
    const [cloudSummary, setCloudSummary] = useState<CloudSummary | null>(null);
    // 26.1 (Enterprise): automatic runs that failed, never reported, or whose
    // reboot did not come back.  null = no engine: the card is not shown.
    const [autoCounts, setAutoCounts] = useState<AutoUpdateCounts | null>(null);
    // loading: the first load is still in flight (cards show their spinners);
    // firstLoadTimedOut: it took too long, so the grid is drawn regardless.
    const [loading, setLoading] = useState<boolean>(true);
    const [firstLoadTimedOut, setFirstLoadTimedOut] = useState<boolean>(false);
    const [settingsOpen, setSettingsOpen] = useState(false);
    const [cardVisibility, setCardVisibility] = useState<Record<string, boolean>>({
        hosts: true,
        updates: true,
        security: true,
        reboot: true,
        antivirus: true,
        opentelemetry: true,
        clocks: true,
        hardware: true,
        backups: true,
    });
    const navigate = useNavigate();
    const { t } = useTranslation();

    // Counts from /hosts/summary (Phase 22.7): the dashboard fetched the
    // whole host list every 30 seconds to show these three numbers.
    const processHostsResponse = (hostsResponse: PromiseSettledResult<HostsSummary>) => {
        if (hostsResponse.status !== 'fulfilled') {
            return;
        }

        const summary = hostsResponse.value;
        setHostsTotal(summary.total);
        setHostStatusColor(getHostStatusColor(summary));
        setRebootRequired(summary.reboot_required);
        setRebootColor(summary.reboot_required > 0 ? COLOR_RED : COLOR_GREEN);
    };

    const processUpdatesResponse = (updatesResponse: PromiseSettledResult<UpdateStatsSummary>) => {
        if (updatesResponse.status === 'rejected') {
            console.error('Failed to fetch updates summary:', updatesResponse.reason);
            return;
        }

        const summary = updatesResponse.value;
        setHostsWithUpdates(summary.hosts_with_updates);
        setUpdatesTotal(summary.total_updates);
        setSecurityUpdates(summary.security_updates);
        setUpdatesColor(summary.hosts_with_updates > 0 ? COLOR_RED : COLOR_GREEN);
        setSecurityColor(summary.security_updates > 0 ? COLOR_RED : COLOR_GREEN);
    };

    const processCoverageResponse = (
        response: PromiseSettledResult<AxiosResponse<{ coverage_percentage: number }>>,
        setCoverage: (value: number) => void,
        setColor: (value: string) => void,
        errorMessage: string
    ) => {
        if (response.status === 'rejected') {
            console.error(errorMessage, response.reason);
            return;
        }

        const coveragePercentage = response.value.data.coverage_percentage;
        setCoverage(Math.round(coveragePercentage));
        setColor(getCoverageColor(coveragePercentage));
    };

    const processClocksResponse = (response: PromiseSettledResult<FleetSummary>) => {
        if (response.status === 'rejected') {
            console.error('Failed to fetch clock summary:', response.reason);
            return;
        }
        const summary = response.value;
        setClocksOut((summary.counts.warning ?? 0) + (summary.counts.critical ?? 0));
        setClocksTotal(summary.total);
        setClocksColor(getClockColor(summary));
    };

    const processHardwareResponse = (response: PromiseSettledResult<HardwareSummary>) => {
        if (response.status === 'rejected') {
            console.error('Failed to fetch hardware summary:', response.reason);
            return;
        }
        const summary = response.value;
        setHardwareOut(needingAttention(summary.counts));
        setHardwareTotal(summary.total);
        setHardwareColor(getHardwareColor(summary));
    };

    const processBackupsResponse = (response: PromiseSettledResult<BackupSummary>) => {
        if (response.status !== 'fulfilled') {
            console.error('Failed to fetch backup summary:', response.reason);
            return;
        }
        const summary = response.value;
        setBackupsOut(summary.attention);
        setBackupsTotal(summary.total);
        setBackupsColor(getBackupColor(summary));
        setBackupsEscrowStale(Boolean(summary.escrow_stale));
        setServerUnprotected(Boolean(summary.server_unprotected));
    };

    // Every card's data, the license-dependent ones (automatic updates, the
    // iCloud note) included, in one settled batch: the first load waits for
    // all of it.  A rejected fetch counts as done.
    const fetchData = useCallback(async () => {
        try {
            const [hostsResponse, updatesResponse, antivirusResponse, otelResponse, clocksResponse, hardwareResponse, backupsResponse, cloudResponse, autoResponse] = await Promise.allSettled([
                doGetHostsSummary(),
                updatesService.getUpdatesSummary(),
                axiosInstance.get('/api/v1/antivirus-coverage'),
                axiosInstance.get('/api/v1/opentelemetry/opentelemetry-coverage'),
                getFleetSummary(),
                getHardwareSummary(),
                getBackupSummary(),
                getCloudSummary(),
                autoUpdatesService.settings(),
            ]);
            setCloudSummary(cloudResponse.status === 'fulfilled' ? cloudResponse.value : null);
            setAutoCounts(autoResponse.status === 'fulfilled' ? autoResponse.value.counts ?? null : null);

            processHostsResponse(hostsResponse);
            processUpdatesResponse(updatesResponse);
            processCoverageResponse(antivirusResponse, setAntivirusCoverage, setAntivirusColor, 'Failed to fetch antivirus coverage:');
            processCoverageResponse(otelResponse, setOtelCoverage, setOtelColor, 'Failed to fetch OpenTelemetry coverage:');
            processClocksResponse(clocksResponse);
            processHardwareResponse(hardwareResponse);
            processBackupsResponse(backupsResponse);
        } catch (error) {
            console.error('Error fetching dashboard data:', error);
        }
    }, []);

    const loadCardPreferences = async () => {
        try {
            const response = await axiosInstance.get('/api/v1/user-preferences/dashboard-cards');
            const prefs = response.data.preferences || [];
            const defaults: Record<string, boolean> = {
                hosts: true,
                updates: true,
                security: true,
                reboot: true,
                antivirus: true,
                opentelemetry: true,
                clocks: true,
                hardware: true,
                backups: true,
            };

            // Index saved prefs in a Map (prototype-pollution-safe), then write
            // ONLY known card keys back into the object.  The user-controlled
            // card_identifier is never used as an object write key, so prototype
            // pollution is impossible (S6109).
            const savedVisible = new Map<string, boolean>(
                Array.isArray(prefs)
                    ? prefs.map(
                          (pref: {
                              card_identifier: string;
                              visible: boolean;
                          }): [string, boolean] => [
                              pref.card_identifier,
                              pref.visible,
                          ],
                      )
                    : [],
            );
            const visibilityMap: Record<string, boolean> = { ...defaults };
            for (const key of Object.keys(defaults)) {
                if (savedVisible.has(key)) {
                    visibilityMap[key] = savedVisible.get(key) ?? defaults[key];
                }
            }

            setCardVisibility(visibilityMap);
        } catch (error) {
            console.error('Error loading card preferences:', error);
            // Keep defaults on error
        }
    };

    useEffect(() => {
        if (!localStorage.getItem('bearer_token')) {
            void navigate("/login");
            return;
        }

        // The first load: card preferences (which cards show) and every
        // card's data.  The refresh below repeats the data every 30 seconds
        // while the tab is visible, without the full-page spinner.
        let active = true;
        const timer = globalThis.setTimeout(() => {
            if (active) setFirstLoadTimedOut(true);
        }, FIRST_LOAD_TIMEOUT_MS);
        void Promise.allSettled([loadCardPreferences(), fetchData()]).then(() => {
            globalThis.clearTimeout(timer);
            if (active) setLoading(false);
        });
        return () => {
            active = false;
            globalThis.clearTimeout(timer);
        };
    }, [navigate, fetchData]);

    useVisiblePolling(fetchData, 30000, Boolean(localStorage.getItem('bearer_token')));

    const handleHostsClick = () => {
        void navigate('/hosts');
    };

    const handleUpdatesClick = () => {
        void navigate('/updates');
    };

    const handleSecurityClick = () => {
        // Navigate to updates page with security filter pre-selected
        void navigate('/updates?securityOnly=true');
    };

    // 26.1 failures and hosts not back; 26.5 reboots waiting and rollouts.
    const autoProblems =
        autoCounts === null ? null : (autoCounts.failed_recent ?? 0) + (autoCounts.reboot_not_back ?? 0);
    const rollouts =
        autoCounts?.rollouts_running === undefined
            ? null
            : { running: autoCounts.rollouts_running, halted: autoCounts.rollouts_halted ?? 0 };

    const handleAutoUpdatesClick = () => {
        void navigate('/settings#update-profiles');
    };

    const handleRebootClick = () => {
        // Navigate to hosts page to show hosts requiring reboot
        void navigate('/hosts');
    };

    const handleAntivirusClick = () => {
        // Navigate to hosts page
        void navigate('/hosts');
    };

    const handleOtelClick = () => {
        // Navigate to hosts page
        void navigate('/hosts');
    };

    // The backups card's note: the most pressing problem first.
    const backupsNote = (): string | null => {
        if (serverUnprotected) {
            return t('dashboard.backupsServerUnprotected', 'This SysManage server has no good backup');
        }
        if (backupsEscrowStale) {
            return t('dashboard.backupsEscrowStale', 'Break-glass key export out of date');
        }
        return dashboardNote(t, cloudSummary);
    };

    const handleSaveSettings = (cards: { identifier: string; visible: boolean }[]) => {
        const visibilityMap: Record<string, boolean> = {};
        cards.forEach((card) => {
            visibilityMap[card.identifier] = card.visible;
        });
        setCardVisibility(visibilityMap);
    };

    return (
        <Box>
            <Box sx={{ display: 'flex', justifyContent: 'flex-end', mb: 2 }}>
                <IconButton
                    onClick={() => setSettingsOpen(true)}
                    color="primary"
                    aria-label={t('dashboard.settings.title', 'Dashboard Settings')}
                >
                    <SettingsIcon />
                </IconButton>
            </Box>

            {/* Hosts that may not boot, or whose updates fail (2026-11-19). */}
            <PackageManagerRepairNotice />
            <DiskSpaceNotice />

            {loading && !firstLoadTimedOut ? (
                <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', py: 10 }}>
                    <CircularProgress size={60} aria-label={t('common.loading', 'Loading...')} />
                </Box>
            ) : (
                <Grid container spacing={3}>
                    {cardVisibility.hosts && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.hosts')}
                                value={hostsTotal}
                                maxValue={hostsTotal || 1}
                                color={hostStatusColor}
                                onClick={handleHostsClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.updates && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.updates')}
                                value={hostsWithUpdates}
                                maxValue={hostsTotal || 1}
                                color={updatesColor}
                                onClick={handleUpdatesClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.security && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.security')}
                                value={securityUpdates}
                                maxValue={updatesTotal || 1}
                                color={securityColor}
                                onClick={handleSecurityClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.reboot && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.rebootRequired')}
                                value={rebootRequired}
                                maxValue={hostsTotal || 1}
                                color={rebootColor}
                                onClick={handleRebootClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {autoProblems !== null && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.autoUpdateProblems', 'Automatic update problems')}
                                value={autoProblems}
                                maxValue={Math.max(autoProblems, 1)}
                                color={autoProblems > 0 ? COLOR_RED : COLOR_GREEN}
                                onClick={handleAutoUpdatesClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {autoCounts?.reboot_waiting !== undefined && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.autoRebootsWaiting', 'Automatic reboots waiting for a window')}
                                value={autoCounts.reboot_waiting}
                                maxValue={Math.max(autoCounts.reboot_waiting, 1)}
                                color={autoCounts.reboot_waiting > 0 ? COLOR_YELLOW : COLOR_GREEN}
                                onClick={handleAutoUpdatesClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {rollouts !== null && (
                        <Grid>
                            <DashboardCard
                                title={
                                    rollouts.halted > 0
                                        ? t('dashboard.rolloutsHalted', 'Rollouts halted: {{count}}', { count: rollouts.halted })
                                        : t('dashboard.rolloutsRunning', 'Rollouts in progress')
                                }
                                value={rollouts.running + rollouts.halted}
                                maxValue={Math.max(rollouts.running + rollouts.halted, 1)}
                                color={rolloutColor(rollouts)}
                                onClick={handleAutoUpdatesClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.antivirus && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.antivirusCoverage')}
                                value={antivirusCoverage}
                                maxValue={100}
                                color={antivirusColor}
                                onClick={handleAntivirusClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.opentelemetry && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.openTelemetryCoverage')}
                                value={otelCoverage}
                                maxValue={100}
                                color={otelColor}
                                onClick={handleOtelClick}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.clocks && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.clocksOutOfBounds', 'Clocks out of bounds')}
                                value={clocksOut}
                                maxValue={clocksTotal || 1}
                                color={clocksColor}
                                onClick={() => void navigate('/time-sync')}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.hardware && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.hardwareNeedsAttention', 'Hardware needing attention')}
                                value={hardwareOut}
                                maxValue={hardwareTotal || 1}
                                color={hardwareColor}
                                onClick={() => void navigate('/hardware-health')}
                                loading={loading}
                            />
                        </Grid>
                    )}
                    {cardVisibility.backups && (
                        <Grid>
                            <DashboardCard
                                title={t('dashboard.backupsAttention', 'Backups needing attention')}
                                value={backupsOut + attentionCount(cloudSummary)}
                                maxValue={(backupsTotal + (cloudSummary?.enabled ? cloudSummary.accounts : 0)) || 1}
                                color={backupsColor}
                                onClick={() => void navigate('/backups')}
                                loading={loading}
                                note={backupsNote()}
                            />
                        </Grid>
                    )}
                </Grid>
            )}

            <DashboardSettingsDialog
                open={settingsOpen}
                onClose={() => setSettingsOpen(false)}
                onSave={handleSaveSettings}
            />
        </Box>
    );
};

export default Dashboard;