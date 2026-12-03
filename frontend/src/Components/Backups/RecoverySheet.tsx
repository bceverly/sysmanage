// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The source host's hardware and network as last seen, beside the machine
 * it is restored onto (ROADMAP 27.2): a checklist to match by hand.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';

import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableHead from '@mui/material/TableHead';
import TableRow from '@mui/material/TableRow';

import { HostSheet } from '../../Services/backupRecovery';

const diskText = (d: HostSheet['disks'][number]): string => {
  const size = d.size_gib ? ` ${d.size_gib} GiB` : '';
  return `${d.name}${size}`;
};

const disks = (sheet?: HostSheet | null): string =>
  (sheet?.disks ?? []).map(diskText).join(', ');

const nics = (sheet?: HostSheet | null): string =>
  (sheet?.nics ?? []).map((n) => [n.name, n.mac, n.ipv4].filter(Boolean).join(' ')).join(', ');

export interface SheetColumn {
  title: string;
  os?: string | null;
  cpus?: number | null;
  memory_mib?: number | null;
  disks?: string;
  nics?: string;
}

export const sheetColumn = (title: string, sheet?: HostSheet | null): SheetColumn => ({
  title, os: sheet?.os, cpus: sheet?.cpus, memory_mib: sheet?.memory_mib, disks: disks(sheet), nics: nics(sheet),
});

const RecoverySheet: React.FC<{ source: SheetColumn; onto?: SheetColumn | null }> = ({ source, onto }) => {
  const { t } = useTranslation();
  const rows: [string, (c: SheetColumn) => React.ReactNode][] = [
    [t('backups.recovery.sheetOs', 'Operating system'), (c) => c.os],
    [t('backups.recovery.sheetCpus', 'CPUs'), (c) => c.cpus],
    [t('backups.recovery.sheetMemory', 'Memory (MiB)'), (c) => c.memory_mib],
    [t('backups.recovery.sheetDisks', 'Disks'), (c) => c.disks],
    [t('backups.recovery.sheetNics', 'Network'), (c) => c.nics],
  ];
  return (
    <Table size="small">
      <TableHead>
        <TableRow>
          <TableCell />
          <TableCell>{source.title}</TableCell>
          {onto && <TableCell>{onto.title}</TableCell>}
        </TableRow>
      </TableHead>
      <TableBody>
        {rows.map(([label, cell]) => (
          <TableRow key={label}>
            <TableCell component="th" scope="row">{label}</TableCell>
            <TableCell>{cell(source) ?? '-'}</TableCell>
            {onto && <TableCell>{cell(onto) ?? '-'}</TableCell>}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
};

export default RecoverySheet;
