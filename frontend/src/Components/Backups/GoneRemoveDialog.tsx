// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Removing the backups of a host that is gone (ROADMAP 28.24).  A safe
 * removal is an ordinary confirmation, offered only when the off-site copy
 * holds every snapshot (or the newest, by the admin's rule); otherwise the
 * removal anyway says plainly that it deletes the only copy and asks for the
 * host's name.  With four-eyes approval on, a second person approves it.
 */

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import {
  Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, TextField, Typography,
} from '@mui/material';

import { GoneEntry, GoneOffsite, removeGoneBackups } from '../../Services/backupGone';
import { apiDetail, formatBytes, formatTime } from './backupLabels';

/** The copies on other targets, one phrase each. */
const copiesText = (t: TFunction, o: GoneOffsite): string =>
  (o.copies ?? []).map((c) => t('backups.gone.offsite.copy', 'Copy on {{target}}: {{covered}} of {{total}} snapshots',
    { target: c.target ?? c.repo_dir, covered: c.covered, total: o.total })).join('; ');

/** What the off-site cloud copy holds. */
const cloudText = (t: TFunction, o: GoneOffsite): string => {
  if (o.excluded) return t('backups.gone.offsite.excluded', 'Not in the cloud copy (its dataset is excluded)');
  switch (o.state) {
    case 'all':
      return o.until
        ? t('backups.gone.offsite.all', 'All snapshots ({{n}}) copied and verified off-site, kept until {{date}}',
          { n: o.total, date: formatTime(o.until) })
        : t('backups.gone.offsite.allCopies', 'All snapshots ({{n}}) have a verified copy on another target',
          { n: o.total });
    case 'newest':
      return t('backups.gone.offsite.newest', 'Only some are copied off-site: {{covered}} of {{total}} snapshots, the newest among them',
        { covered: o.covered, total: o.total });
    case 'some':
      return t('backups.gone.offsite.some', '{{covered}} of {{total}} snapshots copied off-site, not the newest',
        { covered: o.covered, total: o.total });
    case 'none':
      return o.copy
        ? t('backups.gone.offsite.none', 'No snapshot is copied off-site')
        : t('backups.gone.offsite.noCopy', 'No off-site cloud copy');
    default:
      return t('backups.gone.offsite.unknown', 'Off-site status not known yet');
  }
};

/** One line on what the off-site copies hold: the cloud copy, then any
 * copies on other targets. */
export const offsiteText = (t: TFunction, o: GoneOffsite): string => {
  const copies = copiesText(t, o);
  return copies ? `${cloudText(t, o)}; ${copies}` : cloudText(t, o);
};

interface Props {
  entry: GoneEntry;
  fourEyes: boolean;
  onClose: () => void;
  onDone: (message: string) => void;
}

const GoneRemoveDialog: React.FC<Props> = ({ entry, fourEyes, onClose, onDone }) => {
  const { t } = useTranslation();
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const safe = entry.allowed.safe;
  const name = entry.confirm_name;

  const send = async () => {
    setBusy(true);
    setError(null);
    try {
      const out = await removeGoneBackups(entry, safe ? 'safe' : 'anyway', safe ? undefined : typed.trim());
      if (out.status === 'awaiting_approval') {
        onDone(t('backups.gone.sentApproval', 'The removal waits for a second approver.'));
      } else {
        onDone(t('backups.gone.sent', 'The storage host has been asked to remove these backups.'));
      }
    } catch (err) {
      setError(apiDetail(err, t('backups.gone.removeFailed', 'The backups could not be removed.')));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>{t('backups.gone.removeTitle', 'Remove the backups of {{host}}', { host: name })}</DialogTitle>
      <DialogContent>
        <Stack spacing={2}>
          <Typography variant="body2">
            {t('backups.gone.removeFacts', 'Snapshots: {{n}}; size: {{size}}; in {{path}}', {
              n: entry.snapshot_count ?? 0, size: formatBytes(entry.bytes), path: entry.repository_path ?? entry.repo_dir,
            })}
          </Typography>
          <Typography variant="body2">{offsiteText(t, entry.offsite)}</Typography>
          {entry.protected && (
            <Typography variant="body2">
              {t('backups.gone.protectedNote', 'restate protect guards this repository; the storage host clears the protection SysManage set before removing it.')}
            </Typography>
          )}
          {safe ? (
            <Alert severity="info">
              {entry.offsite.until
                ? t('backups.gone.safeHelp', 'The off-site copy is not touched: it stays restorable from the cloud copy until {{date}}. Only the copy on the storage host is removed.',
                  { date: formatTime(entry.offsite.until) })
                : t('backups.gone.safeHelpCopies', 'The copies on other targets are not touched. Only the copy on this storage host is removed.')}
            </Alert>
          ) : (
            <>
              <Alert severity="error" data-testid="gone-only-copy">
                <strong>{t('backups.gone.onlyCopy', 'This deletes the only copy of these backups.')}</strong>{' '}
                {t('backups.gone.onlyCopyHelp', 'Snapshots without a complete, verified off-site copy cannot be restored afterwards. This cannot be undone.')}
              </Alert>
              <TextField
                label={t('backups.gone.typeName', 'Type {{name}} to confirm', { name })}
                value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off"
                slotProps={{ htmlInput: { 'data-testid': 'gone-confirm-name' } }}
              />
            </>
          )}
          {entry.offsite.copy && entry.offsite.covered > 0 && (
            <Alert severity="warning" data-testid="gone-cloud-caveat">
              {t('backups.gone.cloudCaveat', 'Restoring from the cloud copy is slow: restate reads a disk, not the bucket, so the archived copy must first be retrieved whole (from an archive storage class this takes hours) and received onto a storage host. It then needs only that copy, the secret key if the backups are encrypted, and the signer\'s public key to verify them.')}
            </Alert>
          )}
          {!safe && fourEyes && (
            <Alert severity="warning">
              {t('backups.gone.fourEyes', 'A second person with the Manage Backups role must approve this before anything is removed.')}
            </Alert>
          )}
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
        {safe ? (
          <Button variant="contained" onClick={send} disabled={busy}>
            {t('backups.gone.removeSafe', 'Remove from storage')}
          </Button>
        ) : (
          <Button variant="contained" color="error" onClick={send} disabled={busy || typed.trim() !== name}>
            {t('backups.gone.removeAnyway', 'Delete the only copy')}
          </Button>
        )}
      </DialogActions>
    </Dialog>
  );
};

export default GoneRemoveDialog;
