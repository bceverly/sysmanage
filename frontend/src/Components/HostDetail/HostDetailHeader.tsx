// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React from 'react';
import { Box, Typography, Button, IconButton, Chip } from '@mui/material';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import ComputerIcon from '@mui/icons-material/Computer';
import LayersIcon from '@mui/icons-material/Layers';
import SystemUpdateAltIcon from '@mui/icons-material/SystemUpdateAlt';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import PowerSettingsNewIcon from '@mui/icons-material/PowerSettingsNew';
import VpnKeyIcon from '@mui/icons-material/VpnKey';
import AppsIcon from '@mui/icons-material/Apps';
import EditIcon from '@mui/icons-material/Edit';
import AccountTreeIcon from '@mui/icons-material/AccountTree';
import { useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { hasPermissionSync, SecurityRoles } from '../../Services/permissions';
import { SysManageHost } from '../../Services/hosts';
import { useHostAbility } from '../../hooks/useHostAbility';
import AbilityTooltip from '../AbilityTooltip';
import WindowsInsiderBadge from '../WindowsInsiderBadge';
import { useRebootGate } from './useRebootGate';

interface HostDetailHeaderProps {
    host: SysManageHost;
    hostId: string | undefined;
    canEditHostname: boolean;
    handleHostnameEditClick: () => void;
    handleRequestPackages: () => void;
    handleRebootClick: () => void;
    handleShutdownClick: () => void;
    handleReenrollClick: () => void;
    handleUpdateAgent: () => void;
}

const HostDetailHeader: React.FC<HostDetailHeaderProps> = ({
    host,
    hostId,
    canEditHostname,
    handleHostnameEditClick,
    handleRequestPackages,
    handleRebootClick,
    handleShutdownClick,
    handleReenrollClick,
    handleUpdateAgent,
}) => {
    const navigate = useNavigate();
    const { t } = useTranslation();
    // ROADMAP 28.16 (G1): each action disabled, with the reason, when the
    // host's agent cannot run it.
    const hostnameAbility = useHostAbility(host, 'change_hostname');
    const packagesAbility = useHostAbility(host, 'collect_available_packages');
    const shutdownAbility = useHostAbility(host, 'shutdown_system');
    const updateAgentAbility = useHostAbility(host, 'update_agent');
    // A reboot the server refuses as unsafe (2026-11-19) reads as its reason.
    const rebootGate = useRebootGate(host);
    return (
        <>
            <Button
                startIcon={<ArrowBackIcon />}
                onClick={() => navigate('/hosts')}
                sx={{ flexShrink: 0, alignSelf: 'flex-start' }}
            >
                {t('common.back')}
            </Button>

            <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexShrink: 0, flexWrap: 'wrap', gap: 1 }}>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
                    <Typography variant="h4" sx={{ display: 'flex', alignItems: 'center' }}>
                        <ComputerIcon sx={{ mr: 2, fontSize: '2rem' }} />
                        {host.fqdn}
                        {canEditHostname && host.active && (
                            <AbilityTooltip ability={hostnameAbility} title={t('hostDetail.editHostname', 'Edit Hostname')}>
                                <IconButton
                                    size="small"
                                    onClick={handleHostnameEditClick}
                                    sx={{ ml: 1 }}
                                    aria-label={t('hostDetail.editHostname', 'Edit Hostname')}
                                    disabled={!hostnameAbility.allowed}
                                >
                                    <EditIcon fontSize="small" />
                                </IconButton>
                            </AbilityTooltip>
                        )}
                    </Typography>
                    {host.is_image_mode && (
                        <Chip
                            icon={<LayersIcon />}
                            label={t('hostDetail.imageMode.badge', 'Image Mode')}
                            color="primary"
                            size="small"
                            variant="outlined"
                        />
                    )}
                    <WindowsInsiderBadge insider={host.windows_insider} />
                    {host.parent_host_id && (
                        <Button
                            variant="outlined"
                            size="small"
                            startIcon={<AccountTreeIcon />}
                            onClick={() => navigate(`/hosts/${host.parent_host_id}`)}
                            sx={{ textTransform: 'none' }}
                        >
                            {t('hosts.viewParent', 'View Parent Host')}
                        </Button>
                    )}
                </Box>
                <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                    {/* Image-mode hosts get their OS as an immutable image, so the
                        per-package update / available-packages flows do not apply. */}
                    {!host.is_image_mode && (
                        <Button
                            variant="outlined"
                            color="primary"
                            startIcon={<SystemUpdateAltIcon />}
                            onClick={() => navigate(`/updates?host=${hostId}&securityOnly=false`)}
                            disabled={!host.active || (host.security_updates_count || 0) + (host.system_updates_count || 0) === 0}
                        >
                            {t('hosts.updates', 'Updates')}
                        </Button>
                    )}
                    {!host.is_image_mode && (
                        <AbilityTooltip ability={packagesAbility}>
                            <Button
                                variant="outlined"
                                color="primary"
                                startIcon={<AppsIcon />}
                                onClick={handleRequestPackages}
                                disabled={!host.active || !packagesAbility.allowed}
                            >
                                {t('hosts.requestPackages', 'Request Avail. Packages')}
                            </Button>
                        </AbilityTooltip>
                    )}
                    {/* Not safe to reboot (2026-11-19): the server refuses it too. */}
                    <AbilityTooltip ability={rebootGate}>
                        <Button
                            variant="outlined"
                            color="warning"
                            startIcon={<RestartAltIcon />}
                            onClick={handleRebootClick}
                            disabled={!host.active || !rebootGate.allowed}
                        >
                            {t('hosts.reboot', 'Reboot')}
                        </Button>
                    </AbilityTooltip>
                    <AbilityTooltip ability={shutdownAbility}>
                        <Button
                            variant="outlined"
                            color="error"
                            startIcon={<PowerSettingsNewIcon />}
                            onClick={handleShutdownClick}
                            disabled={!host.active || !shutdownAbility.allowed}
                        >
                            {t('hosts.shutdown', 'Shutdown')}
                        </Button>
                    </AbilityTooltip>
                    {hasPermissionSync(SecurityRoles.UPDATE_AGENT) && (
                    <AbilityTooltip ability={updateAgentAbility}>
                        <Button
                            variant="outlined"
                            color="info"
                            startIcon={<SystemUpdateAltIcon />}
                            onClick={handleUpdateAgent}
                            disabled={!host.active || !updateAgentAbility.allowed}
                        >
                            {t('hosts.updateAgent', 'Update Agent')}
                        </Button>
                    </AbilityTooltip>
                    )}
                    {hasPermissionSync(SecurityRoles.APPROVE_HOST_REGISTRATION) && (
                    <Button
                        variant="outlined"
                        color="warning"
                        startIcon={<VpnKeyIcon />}
                        onClick={handleReenrollClick}
                        title={t('hosts.reenrollCodeHint', 'For a reinstalled agent that lost its credential: issues a one-time code that lets it take over this host')}
                    >
                        {t('hosts.reenroll', 'Re-enroll Agent')}
                    </Button>
                    )}
                </Box>
            </Box>        </>
    );
};

export default HostDetailHeader;
