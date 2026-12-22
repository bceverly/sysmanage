// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// OpenBAO's unseal material (init.json: the unseal key and the root token) is
// left out of the server's own backup, so a restore after losing the server
// needs the copy the operator saved.  This warns while nobody has confirmed
// saving the current material, or it changed since; "I have saved the current
// unseal material" records it (Start Vault or Stop Vault).  Shown on the
// OpenBAO card and the Backups page (ROADMAP 28.5, 2026-12-22).  Nothing for
// a user who may not read it, or when OpenBAO is not configured.

import React, { useCallback, useEffect, useState } from 'react';
import { Alert, Button } from '@mui/material';
import { useTranslation } from 'react-i18next';
import axiosInstance from '../Services/api';
import { hasPermission, SecurityRoles } from '../Services/permissions';
import { formatUTCTimestamp } from '../utils/dateUtils';

export interface UnsealEscrowStatus {
  state: 'ok' | 'unconfirmed' | 'changed' | 'unknown' | 'not_applicable';
  warn: boolean;
  current?: string | null;
  confirmed?: string | null;
  confirmed_at?: string | null;
  confirmed_by?: string | null;
  helper?: boolean;
}

const URL = '/api/v1/openbao/unseal-escrow';

const OpenBAOEscrowAlert: React.FC<{
  showUnknown?: boolean;
  refreshKey?: number;
}> = ({ showUnknown = false, refreshKey = 0 }) => {
  const { t } = useTranslation();
  const [escrow, setEscrow] = useState<UnsealEscrowStatus | null>(null);
  const [canConfirm, setCanConfirm] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const response = await axiosInstance.get(URL);
      setEscrow(response.data);
    } catch {
      setEscrow(null); // no role, or no answer: say nothing
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  useEffect(() => {
    Promise.all([hasPermission(SecurityRoles.START_VAULT), hasPermission(SecurityRoles.STOP_VAULT)])
      .then(([start, stop]) => setCanConfirm(start || stop))
      .catch(() => setCanConfirm(false)); // fail closed: the button stays hidden
  }, []);

  const confirm = async () => {
    setBusy(true);
    setFailed(false);
    try {
      const response = await axiosInstance.post(`${URL}/confirm`);
      setEscrow(response.data);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };

  if (!escrow) return null;
  if (escrow.state === 'unknown' && showUnknown) {
    return (
      <Alert severity="info" sx={{ mt: 1, mb: 2 }} data-testid="openbao-escrow-unknown">
        {t('openbao.escrow.unknown',
          "SysManage cannot check on this server whether OpenBAO's unseal material is saved: it has no fingerprint of it here. Keep a copy of the unseal key and root token somewhere safe, away from this server.")}
      </Alert>
    );
  }
  if (!escrow.warn) return null;
  const message = escrow.state === 'changed'
    ? t('openbao.escrow.changed',
      "OpenBAO's unseal material (init.json: the unseal key and the root token) has changed since {{who}} confirmed saving a copy on {{when}}. The server's backups leave it out, so save the new copy somewhere safe, away from this server, then confirm.",
      { who: escrow.confirmed_by ?? '', when: formatUTCTimestamp(escrow.confirmed_at ?? '') })
    : t('openbao.escrow.unconfirmed',
      "Nobody has confirmed saving a copy of OpenBAO's unseal material (init.json: the unseal key and the root token). The server's backups leave it out, so without that copy a restore after losing this server cannot open OpenBAO. Save it somewhere safe, away from this server, then confirm.");
  return (
    <Alert severity="warning" sx={{ mt: 1, mb: 2 }} data-testid="openbao-escrow-warning"
      action={canConfirm ? (
        <Button color="inherit" size="small" disabled={busy} onClick={() => { void confirm(); }}>
          {t('openbao.escrow.confirm', 'I have saved the current unseal material')}
        </Button>
      ) : undefined}>
      {message}
      {failed && (
        <div>
          {t('openbao.escrow.confirmFailed', 'The confirmation was not saved. Try again.')}
        </div>
      )}
    </Alert>
  );
};

export default OpenBAOEscrowAlert;
