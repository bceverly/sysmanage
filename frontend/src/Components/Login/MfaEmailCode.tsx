// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// "Email me a code instead" under the two-factor code field.  Asks the server
// to email a one-time code to the account's own address (never shown here),
// then says so; the emailed code goes in the same field as an authenticator
// or backup code.  The email is written in the page's language.  The server limits how often a code can be sent, so the
// action is also disabled for a minute after a code went out.

import React, { useEffect, useRef, useState } from 'react';
import Alert from '@mui/material/Alert';
import Box from '@mui/material/Box';
import Link from '@mui/material/Link';
import { useTranslation } from 'react-i18next';

import { requestMfaEmailCode } from '../../Services/mfa';
import { isServerUnreachable, loginErrorMessage } from '../../Pages/loginError';

// Matches the server's wait between two emailed codes.
export const EMAIL_CODE_COOLDOWN_MS = 60_000;

interface RequestFailure {
  response?: { status?: number; data?: { detail?: unknown } };
}

interface MfaEmailCodeProps {
  pendingToken: string;
  /** Put the focus back in the code field. */
  onFocusCode: () => void;
  /** The pending token died: go back to the password step. */
  onExpired: () => void;
}

const MfaEmailCode: React.FC<MfaEmailCodeProps> = ({ pendingToken, onFocusCode, onExpired }) => {
  const { t, i18n } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [coolingDown, setCoolingDown] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const failureMessage = (err: unknown): string => {
    const detail = (err as RequestFailure | undefined)?.response?.data?.detail;
    // The server's own reason (email unavailable, wait a minute, too many
    // codes) is already in the user's language.
    if (typeof detail === 'string' && detail) return detail;
    if (isServerUnreachable(err)) return loginErrorMessage(err, t);
    return t('login.mfaEmailFailed', 'The code could not be sent. Try again in a minute.');
  };

  const handleClick = (e: React.MouseEvent) => {
    e.preventDefault();
    setBusy(true);
    setNotice(null);
    setError(null);
    // The email is written in the language this page is showing.
    requestMfaEmailCode(pendingToken, i18n?.resolvedLanguage || i18n?.language)
      .then(() => {
        setNotice(t('login.mfaEmailSent', 'We sent a code to your email address. It expires in 10 minutes.'));
        setCoolingDown(true);
        timer.current = setTimeout(() => setCoolingDown(false), EMAIL_CODE_COOLDOWN_MS);
      })
      .catch((err: unknown) => {
        if ((err as RequestFailure | undefined)?.response?.status === 401) {
          onExpired();
          return;
        }
        setError(failureMessage(err));
      })
      .finally(() => {
        setBusy(false);
        onFocusCode();
      });
  };

  return (
    <Box sx={{ width: '100%', mt: 1 }}>
      <Link
        component="button"
        type="button"
        variant="body2"
        disabled={busy || coolingDown}
        onClick={handleClick}
        data-testid="mfa-email-code"
      >
        {t('login.mfaEmailCode', 'Email me a code instead')}
      </Link>
      {notice && (
        <Alert severity="info" sx={{ width: '100%', mt: 1 }} data-testid="mfa-email-sent">
          {notice}
        </Alert>
      )}
      {error && (
        <Alert severity="warning" sx={{ width: '100%', mt: 1 }} data-testid="mfa-email-error">
          {error}
        </Alert>
      )}
    </Box>
  );
};

export default MfaEmailCode;
