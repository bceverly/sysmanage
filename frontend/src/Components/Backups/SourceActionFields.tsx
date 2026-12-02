// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Taking the old host out of service (ROADMAP 27.2): once the new host has
 * restored and reported in, the source is left, shut down (its agent's own
 * shutdown), or -- Enterprise -- rebooted into PXE to be wiped and enrolled
 * again as a blank host, from an install source picked here.  Nothing is
 * done to the source before the new host is up.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import MenuItem from '@mui/material/MenuItem';
import TextField from '@mui/material/TextField';

import { useModuleLicensed } from '../../hooks/useModuleLicensed';
import { getRebuildOptions } from '../../Services/backupRecovery';

export interface SourceAction {
  action: 'leave' | 'shutdown' | 'wipe';
  wipeSourceId: string;
}

const SourceActionFields: React.FC<{
  hostId: string; fqdn: string; value: SourceAction; onChange: (next: SourceAction) => void;
}> = ({ hostId, fqdn, value, onChange }) => {
  const { t } = useTranslation();
  const pxe = useModuleLicensed('provisioning_engine');
  const [sources, setSources] = useState<{ id: string; name: string }[]>([]);
  const [wired, setWired] = useState<string | null>(null);

  useEffect(() => {
    if (value.action !== 'wipe') return;
    getRebuildOptions(hostId).then((found) => {
      setSources(found.wipe_sources ?? []);
      setWired(found.wired_mac ?? null);
    }).catch(() => setSources([]));
  }, [hostId, value.action]);

  return (
    <>
      <TextField select label={t('backups.recovery.afterLabel', 'Then, with {{host}}', { host: fqdn })}
        value={value.action} onChange={(e) => onChange({ ...value, action: e.target.value as SourceAction['action'] })}
        helperText={t('backups.recovery.afterHelp', 'Done only once the new host has restored and reported in. The new host never takes this host\'s address while this host is up.')}>
        <MenuItem value="leave">{t('backups.recovery.afterLeave', 'Leave it running')}</MenuItem>
        <MenuItem value="shutdown">{t('backups.recovery.afterShutdown', 'Shut it down')}</MenuItem>
        {pxe && (
          <MenuItem value="wipe">{t('backups.recovery.afterWipe', 'Wipe it over PXE and enroll it again as a blank host')}</MenuItem>
        )}
      </TextField>
      {value.action === 'wipe' && (
        <TextField select label={t('backups.recovery.wipeSource', 'Install source to wipe it with')}
          value={value.wipeSourceId} onChange={(e) => onChange({ ...value, wipeSourceId: e.target.value })}
          helperText={wired
            ? t('backups.recovery.wipeHelp', 'It reboots and boots {{mac}} from the network; it must be set to boot from the network first, or it comes back from its own disk and is left as it is.', { mac: wired })
            : t('backups.recovery.wipeNoNic', 'This host has no active wired network interface with an address, so it cannot be wiped over PXE.')}>
          {sources.map((s) => <MenuItem key={s.id} value={s.id}>{s.name}</MenuItem>)}
        </TextField>
      )}
    </>
  );
};

export default SourceActionFields;
