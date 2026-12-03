// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Recoveries (ROADMAP 27.2): every restore onto another host, clone,
 * migration, rebuild and restore drill, the step it is on, what it did to
 * the old host, and Cancel for one still under way.
 */

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

import Alert from '@mui/material/Alert';
import Button from '@mui/material/Button';
import Card from '@mui/material/Card';
import CardContent from '@mui/material/CardContent';
import Chip from '@mui/material/Chip';
import Table from '@mui/material/Table';
import TableBody from '@mui/material/TableBody';
import TableCell from '@mui/material/TableCell';
import TableHead from '@mui/material/TableHead';
import TableRow from '@mui/material/TableRow';
import Typography from '@mui/material/Typography';

import { useVisiblePolling } from '../../hooks/useVisiblePolling';
import { cancelRecovery, listRecoveries, Recovery } from '../../Services/backupRecovery';
import { apiDetail } from './backupLabels';

const FINAL = new Set(['done', 'failed', 'canceled']);

const stateColor = (state: string): 'error' | 'success' | 'default' => {
  if (state === 'failed') return 'error';
  if (state === 'done') return 'success';
  return 'default';
};

export const recoveryKind = (t: TFunction, kind: string): string => ({
  restore_to: t('backups.recoveries.kindRestoreTo', 'Restore to another host'),
  clone: t('backups.recoveries.kindClone', 'Clone to a virtual machine'),
  migrate: t('backups.recoveries.kindMigrate', 'Migration'),
  rebuild: t('backups.recoveries.kindRebuild', 'Rebuild over PXE'),
  drill: t('backups.recoveries.kindDrill', 'Restore drill'),
} as Record<string, string>)[kind] ?? kind;

export const recoveryState = (t: TFunction, state: string): string => ({
  capturing: t('backups.recoveries.capturing', 'Taking a fresh backup'),
  granting: t('backups.recoveries.granting', 'Granting the restore'),
  restoring: t('backups.recoveries.restoring', 'Restoring'),
  rebooting: t('backups.recoveries.rebooting', 'Rebooting'),
  seeding: t('backups.recoveries.seeding', 'Writing the installer seed'),
  building: t('backups.recoveries.building', 'Installing and enrolling'),
  waiting_boot: t('backups.recoveries.waitingBoot', 'Waiting for the machine to boot from the network'),
  installing: t('backups.recoveries.installing', 'Installing from the snapshot'),
  probing: t('backups.recoveries.probing', 'Running the drill\'s checks'),
  source_action: t('backups.recoveries.sourceAction', 'Taking the old host out of service'),
  done: t('backups.recoveries.done', 'Done'),
  failed: t('backups.recoveries.failed', 'Failed'),
  canceled: t('backups.recoveries.canceled', 'Canceled'),
} as Record<string, string>)[state] ?? state;

const sourceNote = (t: TFunction, r: Recovery): string => {
  if (r.source_action === 'shutdown') {
    return r.source_state ? t('backups.recoveries.shutDown', 'Shut down') : t('backups.recoveries.toShutDown', 'To be shut down');
  }
  if (r.source_action === 'wipe') {
    return ({
      rebooting: t('backups.recoveries.wipeRebooting', 'Rebooting into PXE'),
      wiping: t('backups.recoveries.wiping', 'Being wiped'),
      not_wiped: t('backups.recoveries.notWiped', 'Not wiped: it booted from its own disk'),
      refused: t('backups.recoveries.wipeRefused', 'Not wiped'),
    } as Record<string, string>)[r.source_state ?? ''] ?? t('backups.recoveries.toWipe', 'To be wiped');
  }
  return t('backups.recoveries.left', 'Left as it is');
};

const BackupRecoveriesCard: React.FC<{ canRestore: boolean; refreshKey?: number }> = ({ canRestore, refreshKey }) => {
  const { t } = useTranslation();
  const [rows, setRows] = useState<Recovery[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setRows(await listRecoveries());
    } catch {
      setRows(null);
    }
  }, []);
  useEffect(() => { void load(); }, [load, refreshKey]);
  useVisiblePolling(load, 15000, !!rows?.some((r) => !FINAL.has(r.state)));

  if (!rows || rows.length === 0) return null;
  const cancel = async (id: string) => {
    setError(null);
    try {
      await cancelRecovery(id);
      await load();
    } catch (err) {
      setError(apiDetail(err, t('backups.recoveries.cancelFailed', 'The recovery could not be canceled.')));
    }
  };
  return (
    <Card>
      <CardContent>
        <Typography variant="h6" sx={{ mb: 1 }}>{t('backups.recoveries.title', 'Recoveries')}</Typography>
        {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>{t('backups.recoveries.kind', 'Kind')}</TableCell>
              <TableCell>{t('backups.recoveries.source', 'Host')}</TableCell>
              <TableCell>{t('backups.recoveries.onto', 'Restored onto')}</TableCell>
              <TableCell>{t('backups.recoveries.state', 'Step')}</TableCell>
              <TableCell>{t('backups.recoveries.oldHost', 'Old host')}</TableCell>
              <TableCell />
            </TableRow>
          </TableHead>
          <TableBody>
            {rows.map((r) => (
              <TableRow key={r.id}>
                <TableCell>{recoveryKind(t, r.kind)}</TableCell>
                <TableCell>{r.source}</TableCell>
                <TableCell>{r.new_host ?? r.target ?? r.name ?? r.mac}</TableCell>
                <TableCell>
                  <Chip size="small" label={recoveryState(t, r.state)}
                    color={stateColor(r.state)} />
                  {r.message && <Typography variant="caption" display="block">{r.message}</Typography>}
                </TableCell>
                <TableCell>{r.kind === 'drill' ? '-' : sourceNote(t, r)}</TableCell>
                <TableCell>
                  {canRestore && !FINAL.has(r.state) && (
                    <Button size="small" onClick={() => void cancel(r.id)}>{t('common.cancel', 'Cancel')}</Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </CardContent>
    </Card>
  );
};

export default BackupRecoveriesCard;
