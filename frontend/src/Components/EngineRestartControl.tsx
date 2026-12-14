// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useEffect, useRef, useState } from 'react';
import { Box, Button, CircularProgress } from '@mui/material';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogContentText from '@mui/material/DialogContentText';
import DialogTitle from '@mui/material/DialogTitle';
import { useTranslation } from 'react-i18next';
import api from '../Services/api';

// How often the page asks whether SysManage is back, and for how long.  A
// cron watcher (BSD, Alpine, Windows) can take a minute to notice the
// request, and the restart itself takes a while on a busy server.
export const RESTART_POLL_MS = 3000;
export const RESTART_TIMEOUT_MS = 4 * 60 * 1000;

type Phase = 'idle' | 'confirm' | 'restarting' | 'timeout' | 'error';

interface Props {
  // The host has the restart helper a package installs (the button works).
  helperAvailable: boolean;
  // A restart request is already waiting for the helper.
  requested: boolean;
  // How to restart SysManage by hand on this host.
  restartCommand: string;
}

interface CompatAnswer {
  restart_pending?: unknown[];
}

const commandSx = {
  fontFamily: 'monospace',
  backgroundColor: 'rgba(0, 0, 0, 0.2)',
  px: 0.75,
  py: 0.25,
  borderRadius: 0.5,
};

/** True once the server answers again AND runs the downloaded engines. */
async function serverIsBack(): Promise<boolean> {
  try {
    await api.get('/api/health');
    const compat = await api.get<CompatAnswer>('/api/v1/license/module-compat');
    return (compat.data?.restart_pending ?? []).length === 0;
  } catch {
    return false; // down, or nginx answering 502 while it starts
  }
}

function errorDetail(error: unknown): string | undefined {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data
    ?.detail;
  return typeof detail === 'string' ? detail : undefined;
}

/**
 * "Restart SysManage now" on the engine-update banner (administrators only;
 * the banner only gets restart_pending for them).  The server never restarts
 * itself: the POST writes a request file and a root-side watcher installed
 * by the package restarts it from outside its process tree.  The page then
 * waits until the server answers again with no engine left to load, and
 * reloads.  Without a helper (a development checkout, the snap, Homebrew)
 * the restart command is shown instead.
 */
const EngineRestartControl: React.FC<Props> = ({ helperAvailable, requested, restartCommand }) => {
  const { t } = useTranslation();
  const [phase, setPhase] = useState<Phase>(requested ? 'restarting' : 'idle');
  const [message, setMessage] = useState<string>('');
  const timer = useRef<ReturnType<typeof globalThis.setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) {
      globalThis.clearTimeout(timer.current);
    }
  }, []);

  // Another administrator asked first (the banner refreshes every minute).
  useEffect(() => {
    if (requested) {
      setPhase((current) => (current === 'idle' ? 'restarting' : current));
    }
  }, [requested]);

  useEffect(() => {
    if (phase !== 'restarting') {
      return;
    }
    const deadline = Date.now() + RESTART_TIMEOUT_MS;
    const poll = async () => {
      if (await serverIsBack()) {
        globalThis.location.reload();
        return;
      }
      if (Date.now() >= deadline) {
        setPhase('timeout');
        return;
      }
      timer.current = globalThis.setTimeout(poll, RESTART_POLL_MS);
    };
    timer.current = globalThis.setTimeout(poll, RESTART_POLL_MS);
  }, [phase]);

  const confirm = async () => {
    try {
      await api.post('/api/v1/license/restart-server');
      setPhase('restarting');
    } catch (error) {
      setMessage(
        errorDetail(error)
          ?? t('engineRestart.requestFailed', 'SysManage could not request the restart.'),
      );
      setPhase('error');
    }
  };

  const command = <Box component="code" sx={commandSx}>{restartCommand}</Box>;

  if (!helperAvailable) {
    return (
      <Box sx={{ mt: 1 }} data-testid="engine-restart-manual">
        {t('engineRestart.manual', 'Run this on the server to restart SysManage:')} {command}
      </Box>
    );
  }

  if (phase === 'restarting') {
    return (
      <Box sx={{ mt: 1, display: 'flex', alignItems: 'center', gap: 1 }} role="status">
        <CircularProgress size={16} color="inherit" />
        {t(
          'engineRestart.restarting',
          'Restarting... SysManage restarts within about a minute, and this page reloads when it is back.',
        )}
      </Box>
    );
  }

  return (
    <Box sx={{ mt: 1 }}>
      {phase === 'timeout' && (
        <Box sx={{ mb: 1 }} role="alert">
          {t(
            'engineRestart.timeout',
            'SysManage has not come back with the new engines yet. Check the server, or restart it by hand:',
          )}{' '}
          {command}
        </Box>
      )}
      {phase === 'error' && (
        <Box sx={{ mb: 1 }} role="alert">
          {message}
        </Box>
      )}
      <Button
        variant="contained"
        color="inherit"
        size="small"
        sx={{ color: 'warning.dark' }}
        onClick={() => setPhase('confirm')}
      >
        {t('engineRestart.button', 'Restart SysManage now')}
      </Button>
      <Dialog open={phase === 'confirm'} onClose={() => setPhase('idle')}>
        <DialogTitle>{t('engineRestart.confirmTitle', 'Restart SysManage?')}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            {t(
              'engineRestart.confirmBody',
              'SysManage restarts to load the downloaded engines. Agents reconnect automatically, but work in progress on the server is interrupted. It takes up to about a minute.',
            )}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPhase('idle')}>{t('common.cancel', 'Cancel')}</Button>
          <Button variant="contained" color="warning" onClick={() => void confirm()}>
            {t('engineRestart.confirm', 'Restart now')}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default EngineRestartControl;
