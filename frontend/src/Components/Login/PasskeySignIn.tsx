// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Passwordless sign-in on the login page's email step.
 *
 * Two ways in, both ending at /api/auth/passkey/login/verify:
 *
 * * Autofill (conditional mediation): while the email step is shown, the
 *   browser offers this site's passkeys in the email field's suggestions.
 *   Picking one signs in; nothing is shown when the browser has none.
 * * A "Sign in with a passkey" button, for browsers without autofill
 *   support or when the user prefers the browser's own dialog.
 *
 * Only one WebAuthn request may be pending, so the button cancels the
 * waiting autofill request first, and leaving the email step cancels it too.
 * The server decides whether the account may sign in without a password.
 */

import React, { useEffect, useRef, useState } from 'react';
import { Alert, Box, Button, CircularProgress } from '@mui/material';
import FingerprintIcon from '@mui/icons-material/Fingerprint';
import { useTranslation } from 'react-i18next';

import {
  browserProblem,
  conditionalUiAvailable,
  getPasskeyEnvironment,
  isCancelled,
  signInWithPasskey,
  type SignInResult,
} from '../../Services/passkeys';
import { passkeyErrorText } from '../Passkeys/passkeyText';

interface PasskeySignInProps {
  onSignedIn: (result: SignInResult) => void;
}

const PasskeySignIn: React.FC<PasskeySignInProps> = ({ onSignedIn }) => {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Whether this server's address allows passkeys at all (null: asking).
  const [serverReady, setServerReady] = useState<boolean | null>(null);
  const autofill = useRef<AbortController | null>(null);
  const done = useRef(onSignedIn);
  done.current = onSignedIn;
  const translate = useRef(t);
  translate.current = t;

  useEffect(() => {
    const controller = new AbortController();
    autofill.current = controller;
    void (async () => {
      if (browserProblem() !== null) return;
      try {
        const environment = await getPasskeyEnvironment();
        setServerReady(environment.available);
        if (!environment.available) return;
      } catch {
        setServerReady(false);
        return;
      }
      if (!(await conditionalUiAvailable()) || controller.signal.aborted) return;
      try {
        const result = await signInWithPasskey(true, controller.signal);
        done.current(result);
      } catch (err) {
        if (!controller.signal.aborted && !isCancelled(err)) setError(passkeyErrorText(translate.current, err));
      }
    })();
    return () => controller.abort();
  }, []);

  if (browserProblem() !== null || !serverReady) return null;

  const signInWithButton = async () => {
    autofill.current?.abort();
    setBusy(true);
    setError(null);
    try {
      done.current(await signInWithPasskey(false));
    } catch (err) {
      setError(passkeyErrorText(t, err));
      setBusy(false);
    }
  };

  return (
    <Box sx={{ width: '100%' }}>
      {error && <Alert severity="error" sx={{ mb: 1 }} data-testid="passkey-signin-error">{error}</Alert>}
      <Button
        fullWidth
        variant="outlined"
        startIcon={busy ? <CircularProgress size={20} color="inherit" /> : <FingerprintIcon />}
        disabled={busy}
        onClick={() => void signInWithButton()}
        data-testid="passkey-signin"
      >
        {t('passkeys.login.signInButton', 'Sign in with a passkey')}
      </Button>
    </Box>
  );
};

export default PasskeySignIn;
