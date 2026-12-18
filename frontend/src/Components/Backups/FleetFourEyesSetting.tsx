// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Four-eyes for fleet-wide commands (Enterprise backup_ops_engine), in the
 * approvals card: the setting (off by default, with how many hosts at once go
 * ahead without a second approver) and how a held command reads in the list.
 * Changing the setting takes the Edit User Security Roles role.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import Button from '@mui/material/Button';
import FormControlLabel from '@mui/material/FormControlLabel';
import Stack from '@mui/material/Stack';
import Switch from '@mui/material/Switch';
import TextField from '@mui/material/TextField';

import type { FleetFourEyes, RestoreRequest } from '../../Services/backupFourEyes';

/** What a held fleet-wide command does, for the approvals list. */
export const fleetWhat = (t: TFunction, r: RestoreRequest): string => {
  const values = { name: r.name ?? '', count: r.hosts ?? 0 };
  switch (r.kind) {
    case 'fleet_command':
      return t('backups.approvals.fleetCommandWhat', 'Send the command {{name}} to {{count}} hosts', values);
    case 'fleet_shell':
      return t('backups.approvals.fleetShellWhat', 'Run the shell command "{{name}}" on {{count}} hosts', values);
    case 'update_run':
      return t('backups.approvals.updateRunWhat', 'Update {{name}} on {{count}} hosts', values);
    case 'os_upgrade':
      return t('backups.approvals.osUpgradeWhat', 'Upgrade the operating system ({{name}}) on {{count}} hosts', values);
    case 'config_job':
      return t('backups.approvals.configJobWhat', 'Run the job template "{{name}}" on {{count}} hosts', values);
    case 'upgrade_profile':
      return t('backups.approvals.upgradeProfileWhat', 'Run the update profile "{{name}}" now on {{count}} hosts', values);
    case 'pm_repair':
      return t('backups.approvals.pmRepairWhat', 'Repair the package manager on {{count}} hosts', values);
    case 'antivirus_deploy':
      return t('backups.approvals.antivirusWhat', 'Deploy antivirus to {{count}} hosts', values);
    case 'backup_equip':
      return t('backups.approvals.equipWhat', 'Equip {{count}} hosts for backup', values);
    case 'smart_install':
      return t('backups.approvals.smartInstallWhat', 'Install {{name}} on {{count}} hosts', values);
    case 'clock_resync':
      return t('backups.approvals.clockResyncWhat', 'Step the clocks of {{count}} hosts', values);
    case 'host_reboot':
      return t('backups.approvals.hostRebootWhat', 'Reboot {{count}} hosts', values);
    case 'host_shutdown':
      return t('backups.approvals.hostShutdownWhat', 'Shut down {{count}} hosts', values);
    case 'agent_update':
      return t('backups.approvals.agentUpdateWhat', 'Update the agent on {{count}} hosts', values);
    case 'otel_deploy':
      return t('backups.approvals.otelDeployWhat', 'Deploy OpenTelemetry to {{count}} hosts', values);
    default:
      return t('backups.approvals.fleetOtherWhat', 'A command to {{count}} hosts', values);
  }
};

const FleetFourEyesSetting: React.FC<{
  fleet: FleetFourEyes;
  onSave: (enabled: boolean, hosts: number) => void;
}> = ({ fleet, onSave }) => {
  const { t } = useTranslation();
  const [hosts, setHosts] = useState(String(fleet.hosts));
  useEffect(() => { setHosts(String(fleet.hosts)); }, [fleet.hosts]);
  const count = Number.parseInt(hosts, 10);
  const valid = Number.isInteger(count) && count >= 1 && count <= 100000;

  return (
    <Stack direction="row" spacing={2} alignItems="center" sx={{ mb: 1, flexWrap: 'wrap' }}>
      <FormControlLabel
        control={<Switch checked={fleet.enabled} disabled={!fleet.can_edit}
          slotProps={{ input: { role: 'switch', 'aria-label': t('backups.approvals.fleetSetting', 'Commands aimed at many hosts at once need a second approver') } }}
          onChange={(e) => onSave(e.target.checked, valid ? count : fleet.hosts)} />}
        label={t('backups.approvals.fleetSetting', 'Commands aimed at many hosts at once need a second approver')} />
      <TextField size="small" type="number" sx={{ width: 200 }}
        label={t('backups.approvals.fleetHostsLabel', 'More hosts than')}
        value={hosts} disabled={!fleet.can_edit} error={!valid}
        onChange={(e) => setHosts(e.target.value)}
        slotProps={{ htmlInput: { min: 1, max: 100000 } }} />
      <Button size="small" disabled={!fleet.can_edit || !valid || count === fleet.hosts}
        onClick={() => onSave(fleet.enabled, count)}>
        {t('backups.approvals.fleetSave', 'Save')}
      </Button>
    </Stack>
  );
};

export default FleetFourEyesSetting;
