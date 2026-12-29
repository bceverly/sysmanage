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
  if (r.hosts === null) {
    // Every host at a federation site that never reported its count (28.5).
    return t('backups.approvals.unknownCountWhat', '{{name}} (every host at a site that has not reported how many it has)', values);
  }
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
    case 'host_delete':
      return t('backups.approvals.hostDeleteWhat', 'Delete {{count}} hosts', values);
    case 'mw_quarantine':
      return t('backups.approvals.mwQuarantineWhat', 'Quarantine malware findings on {{count}} hosts', values);
    case 'mw_restore':
      return t('backups.approvals.mwRestoreWhat', 'Restore quarantined files on {{count}} hosts', values);
    case 'sched_cfg_job':
      return t('backups.approvals.schedCfgJobWhat', 'Approve the schedule of job template {{name}} ({{count}} hosts)', values);
    case 'sched_cfg_assign':
      return t('backups.approvals.schedCfgAssignWhat', 'Approve the schedule of configuration profile {{name}} ({{count}} hosts)', values);
    case 'sched_upd_prof':
      return t('backups.approvals.schedUpdProfWhat', 'Approve the schedule of upgrade profile {{name}} ({{count}} hosts)', values);
    case 'host_command':
      return t('backups.approvals.hostCommandWhat', '{{name}} (after commands to {{count}} hosts one at a time)', values);
    case 'ubuntu_pro':
      return t('backups.approvals.ubuntuProWhat', 'Attach {{count}} hosts to Ubuntu Pro', values);
    default:
      return t('backups.approvals.fleetOtherWhat', 'A command to {{count}} hosts', values);
  }
};

const FleetFourEyesSetting: React.FC<{
  fleet: FleetFourEyes;
  onSave: (enabled: boolean, hosts: number, window: number) => void;
}> = ({ fleet, onSave }) => {
  const { t } = useTranslation();
  const savedWindow = fleet.window ?? 10;
  const [hosts, setHosts] = useState(String(fleet.hosts));
  const [window, setWindow] = useState(String(savedWindow));
  useEffect(() => { setHosts(String(fleet.hosts)); }, [fleet.hosts]);
  useEffect(() => { setWindow(String(savedWindow)); }, [savedWindow]);
  const count = Number.parseInt(hosts, 10);
  const valid = Number.isInteger(count) && count >= 1 && count <= 100000;
  // The rate-based hold's window in minutes (28.5, 2026-12-18).
  const minutes = Number.parseInt(window, 10);
  const windowValid = Number.isInteger(minutes) && minutes >= 1 && minutes <= 1440;
  const changed = count !== fleet.hosts || minutes !== savedWindow;

  return (
    <Stack direction="row" spacing={2} sx={{ alignItems: 'center', mb: 1, flexWrap: 'wrap' }}>
      <FormControlLabel
        control={<Switch checked={fleet.enabled} disabled={!fleet.can_edit}
          slotProps={{ input: { role: 'switch', 'aria-label': t('backups.approvals.fleetSetting', 'Commands aimed at many hosts at once need a second approver') } }}
          onChange={(e) => onSave(e.target.checked, valid ? count : fleet.hosts, windowValid ? minutes : savedWindow)} />}
        label={t('backups.approvals.fleetSetting', 'Commands aimed at many hosts at once need a second approver')} />
      <TextField size="small" type="number" sx={{ width: 200 }}
        label={t('backups.approvals.fleetHostsLabel', 'More hosts than')}
        value={hosts} disabled={!fleet.can_edit} error={!valid}
        onChange={(e) => setHosts(e.target.value)}
        slotProps={{ htmlInput: { min: 1, max: 100000 } }} />
      <TextField size="small" type="number" sx={{ width: 160 }}
        label={t('backups.approvals.fleetWindowLabel', 'Within minutes')}
        value={window} disabled={!fleet.can_edit} error={!windowValid}
        onChange={(e) => setWindow(e.target.value)}
        slotProps={{ htmlInput: { min: 1, max: 1440 } }} />
      <Button size="small" disabled={!fleet.can_edit || !valid || !windowValid || !changed}
        onClick={() => onSave(fleet.enabled, count, minutes)}>
        {t('backups.approvals.fleetSave', 'Save')}
      </Button>
    </Stack>
  );
};

export default FleetFourEyesSetting;
