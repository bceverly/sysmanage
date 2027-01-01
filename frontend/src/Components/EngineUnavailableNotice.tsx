// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useState } from 'react';
import { Alert, AlertTitle, Box } from '@mui/material';
import { useTranslation } from 'react-i18next';

// An entitled Pro+ engine the license server has no build of for this
// server's platform and Python version (administrators only;
// backend/licensing/engine_unavailable.py).
export interface UnavailableEngineEntry {
  code: string;
  reason?: string;
  message?: string;
  platform?: string;
  architecture?: string;
  python_version?: string;
  // An earlier build is loaded and stays in use.
  installed?: boolean;
}

const DISMISSED_KEY = 'engineUnavailableDismissed';

const entryKey = (e: UnavailableEngineEntry): string =>
  `${e.code}@${e.platform ?? ''}/${e.architecture ?? ''}/${e.python_version ?? ''}`;

function readDismissed(): string[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(DISMISSED_KEY) ?? '[]');
    return Array.isArray(parsed) ? parsed.filter((v): v is string => typeof v === 'string') : [];
  } catch {
    return [];
  }
}

interface Props {
  engines: UnavailableEngineEntry[];
  // Called after the notice is dismissed (the banner re-measures).
  onDismiss?: () => void;
}

/**
 * Pro+ engines this server is entitled to but cannot get: the license server
 * has no build for its platform or Python version yet.  Dismissable; it
 * comes back if another engine (or another platform) is affected.
 */
const EngineUnavailableNotice: React.FC<Props> = ({ engines, onDismiss }) => {
  const { t } = useTranslation();
  const [dismissed, setDismissed] = useState<string[]>(readDismissed);
  const shown = engines.filter((e) => !dismissed.includes(entryKey(e)));
  if (shown.length === 0) {
    return null;
  }

  const dismiss = () => {
    const next = [...dismissed, ...shown.map(entryKey)];
    setDismissed(next);
    try {
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(next.slice(-200)));
    } catch {
      // storage full or blocked: dismissed for this page only
    }
    onDismiss?.();
  };

  return (
    <Alert
      severity="info"
      variant="filled"
      sx={{ borderRadius: 0 }}
      onClose={dismiss}
      closeText={t('common.close', 'Close')}
      data-testid="engine-unavailable-banner"
    >
      <AlertTitle>
        {t('migrationCompat.unavailableTitle', 'Pro+ engines with no build for this server yet')}
      </AlertTitle>
      {t(
        'migrationCompat.unavailableIntro',
        'The license server has no build of these Pro+ engines for this server\'s platform and Python version yet. A build is installed as soon as one is published.',
      )}
      <Box component="ul" sx={{ mt: 1, mb: 0, pl: 3 }}>
        {shown.map((e) => (
          <li key={entryKey(e)} title={e.message}>
            <strong>{e.code}</strong>
            {` (${e.platform ?? ''}/${e.architecture ?? ''}, Python ${e.python_version ?? ''}) -- `}
            {e.installed
              ? t('migrationCompat.unavailableKept', 'the installed version stays in use')
              : t('migrationCompat.unavailableMissing', 'not installed, so its features are not available')}
          </li>
        ))}
      </Box>
    </Alert>
  );
};

export default EngineUnavailableNotice;
