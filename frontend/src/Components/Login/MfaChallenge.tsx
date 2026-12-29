// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Step two of a password sign-in: the second factor.
 *
 * ``/api/login`` answered ``{mfa_required, pending_token, methods}``.  The
 * methods come in the order to offer them: a passkey first when the account
 * has one, then the authenticator app, backup codes and an emailed code.
 * When the administrator requires phishing-resistant sign-in, only the
 * passkey (and backup codes, for recovery) are offered.  A server that
 * predates ``methods`` gets the code field and the email link, as before.
 */

import React, { useRef, useState } from 'react';
import { Alert, Box, Button, CircularProgress, Divider, Link, TextField, Typography } from '@mui/material';
import FingerprintIcon from '@mui/icons-material/Fingerprint';
import { useTranslation } from 'react-i18next';

import api from '../../Services/api';
import { signInWithPasskeySecondFactor } from '../../Services/passkeys';
import { isServerUnreachable, loginErrorMessage } from '../../Pages/loginError';
import MfaEmailCode from './MfaEmailCode';
import { browserProblemText, passkeyErrorText } from '../Passkeys/passkeyText';

const CODE_METHODS = ['totp', 'backup_code', 'email_otp'];

interface MfaChallengeProps {
  pendingToken: string;
  methods?: string[];
  onDone: (token: string) => void;
  onExpired: () => void;
  onCancel: () => void;
}

const isExpired = (err: unknown): boolean => {
  const data = (err as { response?: { data?: { reason?: string; detail?: unknown } } })?.response?.data || {};
  const detail = typeof data.detail === 'string' ? data.detail : '';
  return data.reason === 'mfa_challenge_expired' || detail.toLowerCase().includes('expired');
};

const PasskeyButton: React.FC<{
  pendingToken: string;
  onDone: (token: string) => void;
  onExpired: () => void;
}> = ({ pendingToken, onDone, onExpired }) => {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const blocked = browserProblemText(t);
  const signIn = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await signInWithPasskeySecondFactor(pendingToken);
      onDone(result.Authorization);
    } catch (err) {
      if (isExpired(err)) {
        onExpired();
        return;
      }
      setError(passkeyErrorText(t, err));
      setBusy(false);
    }
  };
  return (
    <Box sx={{ width: '100%', mb: 2 }}>
      {blocked && <Alert severity="warning" sx={{ mb: 1 }}>{blocked}</Alert>}
      {error && <Alert severity="error" sx={{ mb: 1 }} data-testid="mfa-passkey-error">{error}</Alert>}
      <Button
        fullWidth
        variant="contained"
        startIcon={busy ? <CircularProgress size={20} color="inherit" /> : <FingerprintIcon />}
        disabled={busy || blocked !== null}
        onClick={() => void signIn()}
        data-testid="mfa-use-passkey"
      >
        {t('passkeys.login.useForSecondFactor', 'Use your passkey')}
      </Button>
    </Box>
  );
};

const MfaChallenge: React.FC<MfaChallengeProps> = ({ pendingToken, methods, onDone, onExpired, onCancel }) => {
  const { t } = useTranslation();
  const [code, setCode] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  const codeRef = useRef<HTMLInputElement>(null);

  const offered = methods ?? CODE_METHODS;
  const passkey = offered.includes('passkey');
  const codes = offered.some((m) => CODE_METHODS.includes(m));
  const backupOnly = codes && offered.filter((m) => CODE_METHODS.includes(m)).every((m) => m === 'backup_code');

  const submit = (e: { preventDefault: () => void }) => {
    e.preventDefault();
    if (code.trim() === '') return;
    setVerifying(true);
    setError(null);
    api.post<{ Authorization?: string }>('/api/auth/mfa/verify', { pending_token: pendingToken, code: code.trim() })
      .then((response) => {
        if (response.data.Authorization) onDone(response.data.Authorization);
      })
      .catch((err) => {
        const status = err?.response?.status;
        if (status === 401 && isExpired(err)) {
          onExpired();
          return;
        }
        if (status === 401) {
          setError(t('login.mfaInvalidCode', 'Invalid code. Try again or use a backup code.'));
        } else if (isServerUnreachable(err)) {
          setError(loginErrorMessage(err, t));
        } else {
          setError(t('login.mfaError', 'Verification failed. Please try again.'));
        }
        setVerifying(false);
      });
  };

  let prompt = t('login.mfaPrompt', 'Enter the 6-digit code from your authenticator app, or one of your backup codes.');
  if (backupOnly) {
    prompt = t('passkeys.login.backupOnlyPrompt', 'If you cannot use your passkey, enter one of your backup codes.');
  } else if (codes && !offered.includes('totp')) {
    prompt = t('passkeys.login.noAppPrompt', 'If you cannot use your passkey, enter one of your backup codes, or have a code sent to you by email.');
  } else if (passkey && !codes) {
    prompt = t('passkeys.login.passkeyOnlyPrompt', 'Sign in with your passkey. Your administrator requires it.');
  }

  return (
    <>
      <Typography component="h1" variant="h5" sx={{ mb: 1 }}>
        {t('login.mfaTitle', 'Two-Factor Authentication')}
      </Typography>
      {passkey && <PasskeyButton pendingToken={pendingToken} onDone={onDone} onExpired={onExpired} />}
      {passkey && codes && (
        <Divider sx={{ width: '100%', mb: 1 }}>{t('passkeys.login.or', 'or')}</Divider>
      )}
      <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2, textAlign: 'center' }}>
        {prompt}
      </Typography>
      {error && (
        <Alert severity="error" sx={{ width: '100%', mb: 2 }}>
          {error}
        </Alert>
      )}
      <Box component="form" onSubmit={submit} noValidate sx={{ mt: 1, width: '100%' }}>
        {codes && (
          <>
            <TextField
              margin="normal"
              required
              fullWidth
              id="mfa-code"
              label={t('login.mfaCode', 'Verification code')}
              name="mfa-code"
              value={code}
              autoComplete="one-time-code"
              autoFocus={!passkey}
              inputRef={codeRef}
              slotProps={{ htmlInput: { inputMode: 'text', autoCapitalize: 'characters' } }}
              onChange={(e) => setCode(e.target.value)}
            />
            {offered.includes('email_otp') && (
              <MfaEmailCode
                pendingToken={pendingToken}
                onFocusCode={() => codeRef.current?.focus()}
                onExpired={onExpired}
              />
            )}
            <Button
              type="submit"
              fullWidth
              variant={passkey ? 'outlined' : 'contained'}
              sx={{ mt: 3, mb: 2 }}
              disabled={verifying || code.trim() === ''}
              startIcon={verifying ? <CircularProgress size={20} color="inherit" /> : undefined}
            >
              {verifying ? t('login.verifying', 'Verifying...') : t('login.mfaVerify', 'Verify')}
            </Button>
          </>
        )}
        <Box sx={{ textAlign: 'center', mt: 2 }}>
          <Link
            component="button"
            variant="body2"
            type="button"
            onClick={(e) => {
              e.preventDefault();
              onCancel();
            }}
          >
            {t('login.mfaCancel', 'Cancel and sign in again')}
          </Link>
        </Box>
      </Box>
    </>
  );
};

export default MfaChallenge;
