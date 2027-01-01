// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The fleet report of reclaimable space (ROADMAP 27.8 S5): what each host's
// latest cleanup plan would free -- its old kernels, unneeded packages and
// package cache -- and the total, the hosts with the most first.

import React from 'react';
import { Box, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { FleetReport } from '../../Services/cleanupPolicies';
import { formatBytes, formatTime } from '../Backups/backupLabels';

const CleanupFleetReport: React.FC<{ report: FleetReport }> = ({ report }) => {
  const { t } = useTranslation();
  if (report.hosts.length === 0) {
    return (
      <Typography variant="body2" sx={{ color: 'text.secondary' }}>
        {t('cleanupPolicies.report.empty', 'No host has a cleanup plan yet. Run a policy (report only is enough) to measure.')}
      </Typography>
    );
  }
  return (
    <Box>
      <Typography variant="body2" sx={{ mb: 1 }}>
        {t(
          'cleanupPolicies.report.total',
          'Reclaimable across the fleet: {{total}} ({{packages}} in packages, {{cache}} in package caches); {{kernels}} old kernels, {{orphans}} unneeded packages.',
          {
            total: formatBytes(report.total_bytes),
            packages: formatBytes(report.package_bytes),
            cache: formatBytes(report.cache_bytes),
            kernels: report.old_kernels,
            orphans: report.orphans,
          },
        )}
      </Typography>
      {report.hosts_unmeasured > 0 && (
        <Typography variant="caption" component="div" sx={{ color: 'text.secondary', mb: 1 }}>
          {t(
            'cleanupPolicies.report.unmeasured',
            'Hosts whose agent does not report sizes yet: {{n}}. Their packages are counted, not their bytes.',
            { n: report.hosts_unmeasured },
          )}
        </Typography>
      )}
      <Box sx={{ overflowX: 'auto' }}>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>{t('cleanupPolicies.report.host', 'Host')}</TableCell>
              <TableCell align="right">{t('cleanupPolicies.report.reclaimable', 'Reclaimable')}</TableCell>
              <TableCell align="right">{t('cleanupPolicies.report.packageBytes', 'Packages')}</TableCell>
              <TableCell align="right">{t('cleanupPolicies.report.cacheBytes', 'Package cache')}</TableCell>
              <TableCell align="right">{t('cleanupPolicies.report.oldKernels', 'Old kernels')}</TableCell>
              <TableCell align="right">{t('cleanupPolicies.report.orphans', 'Unneeded packages')}</TableCell>
              <TableCell>{t('cleanupPolicies.report.asOf', 'Measured')}</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {report.hosts.map((host) => (
              <TableRow key={host.host_id}>
                <TableCell>{host.hostname ?? host.host_id}</TableCell>
                <TableCell align="right">{formatBytes(host.measured ? host.total_bytes : null)}</TableCell>
                <TableCell align="right">{formatBytes(host.package_bytes)}</TableCell>
                <TableCell align="right">{formatBytes(host.cache_bytes)}</TableCell>
                <TableCell align="right">{host.old_kernels}</TableCell>
                <TableCell align="right">{host.orphans}</TableCell>
                <TableCell>{formatTime(host.as_of)}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </Box>
    </Box>
  );
};

export default CleanupFleetReport;
