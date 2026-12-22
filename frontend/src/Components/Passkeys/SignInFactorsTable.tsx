// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Who signs in with what: password, authenticator app (and backup codes
 * left), passkeys, passwordless, single sign-on; and whether the
 * phishing-resistant requirement covers them and is met.  "Reset sign-in
 * factors" is the administrator's account recovery: it removes the user's
 * passkeys and authenticator app, ends their sessions and restarts their
 * grace period, so they sign in with their password and set up new ones.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Card,
  CardContent,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import { getSignInFactors, resetSignInFactors, type SignInFactorRow } from '../../Services/passkeys';
import { parseUTCTimestamp } from '../../utils/dateUtils';
import { appLocale } from '../../utils/locale';

const RequirementCell: React.FC<{ row: SignInFactorRow }> = ({ row }) => {
  const { t } = useTranslation();
  if (!row.phishing_resistant_required) {
    return <>{t('passkeys.factors.notCovered', 'Not required')}</>;
  }
  if (row.phishing_resistant_ok) {
    return <Chip size="small" color="success" label={t('passkeys.factors.met', 'Requirement met')} />;
  }
  const due = parseUTCTimestamp(row.phishing_resistant_deadline)?.toLocaleDateString(appLocale()) ?? '';
  return (
    <Chip
      size="small"
      color="warning"
      label={t('passkeys.factors.due', 'Passkey needed by {{date}}', { date: due })}
    />
  );
};

const yesNo = (t: (k: string, d: string) => string, value: boolean) =>
  value ? t('passkeys.factors.yes', 'Yes') : t('passkeys.factors.no', 'No');

const SignInFactorsTable: React.FC<{ canReset: boolean }> = ({ canReset }) => {
  const { t } = useTranslation();
  const [rows, setRows] = useState<SignInFactorRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [target, setTarget] = useState<SignInFactorRow | null>(null);

  const load = async () => {
    try {
      setRows(await getSignInFactors());
    } catch {
      setError(t('passkeys.factors.loadError', 'Could not load the sign-in factors.'));
    }
  };

  useEffect(() => {
    void load();
    // Mount-only: the load functions are stable for the component's life.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const reset = async () => {
    if (!target) return;
    try {
      await resetSignInFactors(target.user_id);
      setTarget(null);
      await load();
    } catch {
      setError(t('passkeys.factors.resetError', 'Could not reset the sign-in factors.'));
      setTarget(null);
    }
  };

  return (
    <Card variant="outlined" sx={{ mt: 3 }} data-testid="sign-in-factors">
      <CardContent>
        <Typography variant="h6" gutterBottom>{t('passkeys.factors.title', 'Sign-in factors by user')}</Typography>
        {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
        {rows && (
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>{t('passkeys.factors.user', 'User')}</TableCell>
                <TableCell>{t('passkeys.factors.authenticatorApp', 'Authenticator app')}</TableCell>
                <TableCell>{t('passkeys.factors.passkeys', 'Passkeys')}</TableCell>
                <TableCell>{t('passkeys.factors.passwordless', 'Passwordless')}</TableCell>
                <TableCell>{t('passkeys.factors.sso', 'Single sign-on')}</TableCell>
                <TableCell>{t('passkeys.factors.requirement', 'Passkey requirement')}</TableCell>
                {canReset && <TableCell />}
              </TableRow>
            </TableHead>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.user_id} data-testid="sign-in-factor-row">
                  <TableCell>{row.userid}</TableCell>
                  <TableCell>
                    {row.authenticator_app
                      ? t('passkeys.factors.backupLeft', 'Yes ({{count}} backup codes left)', { count: row.backup_codes_left })
                      : yesNo(t, false)}
                  </TableCell>
                  <TableCell>{row.passkeys}</TableCell>
                  <TableCell>{yesNo(t, row.passwordless)}</TableCell>
                  <TableCell>{yesNo(t, row.single_sign_on)}</TableCell>
                  <TableCell><RequirementCell row={row} /></TableCell>
                  {canReset && (
                    <TableCell align="right">
                      <Button size="small" color="warning" onClick={() => setTarget(row)}>
                        {t('passkeys.factors.reset', 'Reset sign-in factors')}
                      </Button>
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
      <Dialog open={target !== null} onClose={() => setTarget(null)}>
        <DialogTitle>{t('passkeys.factors.resetTitle', 'Reset sign-in factors')}</DialogTitle>
        <DialogContent>
          <Typography variant="body2">
            {t(
              'passkeys.factors.resetBody',
              'Remove every passkey and the authenticator app of {{user}}, and sign them out everywhere? They will sign in with their password and set up new factors; any passkey requirement gives them a new grace period.',
              { user: target?.userid ?? '' },
            )}
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setTarget(null)}>{t('common.cancel', 'Cancel')}</Button>
          <Button color="warning" variant="contained" onClick={() => void reset()}>
            {t('passkeys.factors.resetConfirm', 'Reset')}
          </Button>
        </DialogActions>
      </Dialog>
    </Card>
  );
};

export default SignInFactorsTable;
