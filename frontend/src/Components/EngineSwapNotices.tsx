// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState } from 'react';
import { Alert, AlertTitle, Box } from '@mui/material';
import { useTranslation } from 'react-i18next';

// One engine's last live swap in the worker that answered (administrators
// only; backend/licensing/engine_swap.py).
export interface EngineSwapEntry {
  code: string;
  from_version: string;
  to_version: string;
  // 'swapped', or 'refused' (the installed build stays in use).
  state: string;
  // A refusal's reason code (engine_swap.REASON_*).
  reason?: string;
  at: string;
  pid?: number;
}

// Swaps older than this are no longer announced.
export const SWAP_NOTICE_MS = 24 * 60 * 60 * 1000;
const DISMISSED_KEY = 'engineSwapNoticesDismissed';

const swapKey = (e: EngineSwapEntry): string => `${e.code}@${e.to_version}@${e.state}`;

function readDismissed(): string[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]');
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === 'string') : [];
  } catch {
    return [];
  }
}

function isRecent(e: EngineSwapEntry, now: number): boolean {
  const at = Date.parse(e.at);
  return Number.isNaN(at) || now - at < SWAP_NOTICE_MS;
}

/** The translated reason a live swap was refused. */
export const useSwapReason = (): ((reason?: string) => string) => {
  const { t } = useTranslation();
  return (reason?: string) => {
    switch (reason) {
      case 'not_installed':
        return t('migrationCompat.swapReason.notInstalled', 'no compiled engine is installed');
      case 'copy_failed':
        return t('migrationCompat.swapReason.copyFailed', 'the new build could not be copied for loading; a restart loads it');
      case 'signature':
        return t('migrationCompat.swapReason.signature', 'the new build failed signature verification');
      case 'server_too_old':
        return t('migrationCompat.swapReason.serverTooOld', 'the new build needs a newer SysManage server');
      case 'migration_pending':
        return t('migrationCompat.swapReason.migrationPending', 'the new build waits for the database migrations and is applied once they have run');
      case 'import_failed':
        return t('migrationCompat.swapReason.importFailed', 'the new build did not load');
      case 'routes_failed':
        return t('migrationCompat.swapReason.routesFailed', 'the routes of the new build did not mount');
      case 'seam_failed':
        return t('migrationCompat.swapReason.seamFailed', 'the new build lacks the multi-tenancy hooks');
      case 'downgrade':
        return t('migrationCompat.swapReason.downgrade', 'the offered build is older than one this server already ran (downgrade refused)');
      default:
        return reason ?? '';
    }
  };
};

/**
 * Pro+ engines updated while SysManage kept running (no restart), and the
 * updates a live swap refused.  A swap notice can be dismissed; it also stops
 * after a day.  A refusal stays until a later build is swapped in.
 */
interface Props {
  swaps: EngineSwapEntry[];
  // Called after the swap notice is dismissed (the banner re-measures).
  onDismiss?: () => void;
}

const EngineSwapNotices: React.FC<Props> = ({ swaps, onDismiss }) => {
  const { t } = useTranslation();
  const reasonText = useSwapReason();
  const [dismissed, setDismissed] = useState<string[]>(readDismissed);
  const now = Date.now();
  const swapped = swaps.filter(
    (e) => e.state === 'swapped' && isRecent(e, now) && !dismissed.includes(swapKey(e)),
  );
  const refused = swaps.filter((e) => e.state === 'refused');

  const dismiss = () => {
    const next = [...dismissed, ...swapped.map(swapKey)];
    setDismissed(next);
    try {
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(next.slice(-200)));
    } catch {
      // storage full or blocked: dismissed for this page only
    }
    onDismiss?.();
  };

  return (
    <>
      {swapped.length > 0 && (
        <Alert
          severity="success"
          variant="filled"
          sx={{ borderRadius: 0 }}
          onClose={dismiss}
          closeText={t('common.close', 'Close')}
          data-testid="engine-swapped-banner"
        >
          <AlertTitle>
            {t('migrationCompat.swappedTitle', 'Pro+ engines updated without a restart')}
          </AlertTitle>
          {t(
            'migrationCompat.swappedIntro',
            'These Pro+ engines were updated while SysManage kept running. Reload the page to get their latest screens.',
          )}
          <Box component="ul" sx={{ mt: 1, mb: 0, pl: 3 }}>
            {swapped.map((e) => (
              <li key={swapKey(e)}>
                <strong>{e.code}</strong> {`${e.from_version} -> ${e.to_version}`}
              </li>
            ))}
          </Box>
        </Alert>
      )}
      {refused.length > 0 && (
        <Alert
          severity="warning"
          variant="filled"
          sx={{ borderRadius: 0 }}
          data-testid="engine-refused-banner"
        >
          <AlertTitle>
            {t('migrationCompat.refusedTitle', 'Pro+ engine update not applied')}
          </AlertTitle>
          {t(
            'migrationCompat.refusedIntro',
            'SysManage keeps running the installed version of these Pro+ engines:',
          )}
          <Box component="ul" sx={{ mt: 1, mb: 0, pl: 3 }}>
            {refused.map((e) => (
              <li key={swapKey(e)}>
                <strong>{e.code}</strong> {`${e.from_version} -> ${e.to_version}`}
                {e.reason ? ` -- ${reasonText(e.reason)}` : ''}
              </li>
            ))}
          </Box>
        </Alert>
      )}
    </>
  );
};

export default EngineSwapNotices;
