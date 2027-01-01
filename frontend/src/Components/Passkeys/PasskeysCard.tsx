// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Passkeys on the Profile page: the user's passkeys and security keys
 * (name, created, last used), add / rename / remove, and the passwordless
 * sign-in switch.  Explains when passkeys cannot work here: the page is not
 * a secure context, the browser lacks WebAuthn, or the server's public
 * address is not one browsers accept.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  FormControlLabel,
  Stack,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import FingerprintIcon from '@mui/icons-material/Fingerprint';
import { useTranslation } from 'react-i18next';

import {
  getPasskeys,
  type Passkey,
  type PasskeySummary,
  type Proof,
  regeneratePasskeyBackupCodes,
  registerPasskey,
  removePasskey,
  renamePasskey,
  setPasswordless,
} from '../../Services/passkeys';
import { parseUTCTimestamp } from '../../utils/dateUtils';
import { appLocale } from '../../utils/locale';
import BackupCodesPanel from '../BackupCodesPanel';
import {
  AddPasskeyDialog,
  type CodeKind,
  NewBackupCodesDialog,
  RemovePasskeyDialog,
  RenamePasskeyDialog,
} from './PasskeyDialogs';
import { browserProblemText, passkeyErrorText, serverProblemText } from './passkeyText';

const when = (value: string | null): string => parseUTCTimestamp(value)?.toLocaleString(appLocale()) ?? '';

const PasskeyRow: React.FC<{
  passkey: Passkey;
  onRename: () => void;
  onRemove: () => void;
}> = ({ passkey, onRename, onRemove }) => {
  const { t } = useTranslation();
  return (
    <TableRow data-testid="passkey-row">
      <TableCell>
        {passkey.name}
        {passkey.disabled_at && (
          <Chip
            size="small"
            color="error"
            sx={{ ml: 1 }}
            label={t('passkeys.list.disabledClone', 'Disabled: a copy of this key was detected')}
          />
        )}
      </TableCell>
      <TableCell>{when(passkey.created_at)}</TableCell>
      <TableCell>{passkey.last_used_at ? when(passkey.last_used_at) : t('passkeys.list.neverUsed', 'Not used yet')}</TableCell>
      <TableCell align="right">
        <Button size="small" onClick={onRename}>{t('passkeys.list.rename', 'Rename')}</Button>
        <Button size="small" color="error" onClick={onRemove}>{t('passkeys.list.remove', 'Remove')}</Button>
      </TableCell>
    </TableRow>
  );
};

const PasskeyTable: React.FC<{
  passkeys: Passkey[];
  onRename: (p: Passkey) => void;
  onRemove: (p: Passkey) => void;
}> = ({ passkeys, onRename, onRemove }) => {
  const { t } = useTranslation();
  if (passkeys.length === 0) {
    return (
      <Typography variant="body2" sx={{ color: 'text.secondary', my: 1 }}>
        {t('passkeys.list.empty', 'No passkeys yet.')}
      </Typography>
    );
  }
  return (
    <Table size="small" sx={{ my: 1 }}>
      <TableHead>
        <TableRow>
          <TableCell>{t('passkeys.list.name', 'Name')}</TableCell>
          <TableCell>{t('passkeys.list.created', 'Created')}</TableCell>
          <TableCell>{t('passkeys.list.lastUsed', 'Last used')}</TableCell>
          <TableCell />
        </TableRow>
      </TableHead>
      <TableBody>
        {passkeys.map((p) => (
          <PasskeyRow key={p.id} passkey={p} onRename={() => onRename(p)} onRemove={() => onRemove(p)} />
        ))}
      </TableBody>
    </Table>
  );
};

/** The phishing-resistant requirement, as it applies to this user. */
const RequirementNotice: React.FC<{ summary: PasskeySummary }> = ({ summary }) => {
  const { t } = useTranslation();
  const rule = summary.phishing_resistant;
  if (!rule.in_scope) return null;
  if (rule.satisfied) {
    return (
      <Alert severity="info" sx={{ mb: 1 }}>
        {t('passkeys.requirement.met', 'Your administrator requires a passkey for signing in. You have one, so you are set.')}
      </Alert>
    );
  }
  return (
    <Alert severity="warning" sx={{ mb: 1 }} data-testid="passkey-required-notice">
      {t('passkeys.requirement.due', 'Your administrator requires a passkey for signing in. Register one before {{date}}, or you will not be able to sign in.', {
        date: when(rule.deadline),
      })}
    </Alert>
  );
};

const PasswordlessSwitch: React.FC<{
  summary: PasskeySummary;
  busy: boolean;
  onChange: (enabled: boolean) => void;
}> = ({ summary, busy, onChange }) => {
  const { t } = useTranslation();
  const { policy, enabled } = summary.passwordless;
  const usable = summary.passkeys.some((p) => !p.disabled_at);
  let help = t(
    'passkeys.passwordless.help',
    'Sign in by choosing your passkey in the email field, without typing your password. The passkey checks your fingerprint, face or PIN, so it counts as both factors.',
  );
  if (policy === 'forbidden') {
    help = t('passkeys.passwordless.forbidden', 'Your administrator does not allow passwordless sign-in.');
  } else if (policy === 'required') {
    help = t('passkeys.passwordless.required', 'Your administrator has turned on passwordless sign-in for everyone.');
  }
  return (
    <Box sx={{ mt: 2 }}>
      <FormControlLabel
        control={
          <Switch
            checked={enabled}
            disabled={busy || policy !== 'allowed' || (!enabled && !usable)}
            onChange={(e) => onChange(e.target.checked)}
            slotProps={{
              input: { 'aria-label': t('passkeys.passwordless.label', 'Sign in with a passkey only (passwordless)') }
            }}
          />
        }
        label={t('passkeys.passwordless.label', 'Sign in with a passkey only (passwordless)')}
      />
      <Typography variant="body2" sx={{ color: 'text.secondary' }}>{help}</Typography>
    </Box>
  );
};

/** Backup codes left, for a passkey user without an authenticator app (whose
 *  codes come with the app and are shown on its card). */
const BackupCodesLine: React.FC<{ summary: PasskeySummary; busy: boolean; onNew: () => void }> = ({
  summary,
  busy,
  onNew,
}) => {
  const { t } = useTranslation();
  if (summary.authenticator_enrolled || summary.passkeys.length === 0) return null;
  const left = summary.backup_codes_left ?? 0;
  return (
    <Stack direction="row" spacing={1} data-testid="passkey-backup-codes" sx={{ alignItems: 'center', mt: 2 }}>
      <Chip
        size="small"
        color={left > 2 ? 'default' : 'warning'}
        label={t('passkeys.backupCodes.left', 'Backup codes left: {{left}}', { left })}
      />
      <Button size="small" disabled={busy} onClick={onNew} data-testid="passkey-new-codes">
        {t('passkeys.backupCodes.newButton', 'New backup codes')}
      </Button>
    </Stack>
  );
};

type DialogState =
  | { kind: 'add' }
  | { kind: 'rename'; passkey: Passkey }
  | { kind: 'remove'; passkey: Passkey }
  | { kind: 'codes' }
  | null;

const PasskeysCard: React.FC = () => {
  const { t } = useTranslation();
  const [summary, setSummary] = useState<PasskeySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState<DialogState>(null);
  const [shownCodes, setShownCodes] = useState<string[] | null>(null);

  const refresh = async () => {
    try {
      setSummary(await getPasskeys());
    } catch {
      setError(t('passkeys.loadError', 'Could not load your passkeys.'));
    }
  };

  useEffect(() => {
    void refresh();
    // Mount-only: the load functions are stable for the component's life.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      setNotice(done);
      await refresh();
    } catch (err) {
      setError(passkeyErrorText(t, err));
    } finally {
      // Closed either way, so the outcome on the card is not hidden behind it.
      setDialog(null);
      setBusy(false);
    }
  };

  const add = (name: string, proof: Proof) =>
    run(async () => {
      const result = await registerPasskey(name, proof);
      if (result.backupCodes?.length) setShownCodes(result.backupCodes);
    }, t('passkeys.added', 'Passkey added.'));
  const newCodes = (proof: Proof) =>
    run(async () => {
      setShownCodes(await regeneratePasskeyBackupCodes(proof));
    }, t('passkeys.backupCodes.renewed', 'New backup codes issued. The old ones no longer work.'));
  const rename = (passkey: Passkey, name: string) =>
    run(() => renamePasskey(passkey.id, name), t('passkeys.renamed', 'Passkey renamed.'));
  const remove = (passkey: Passkey, proof: Proof) =>
    run(() => removePasskey(passkey.id, proof), t('passkeys.removed', 'Passkey removed.'));
  const toggle = (enabled: boolean) =>
    run(
      () => setPasswordless(enabled),
      enabled
        ? t('passkeys.passwordless.on', 'Passwordless sign-in is on.')
        : t('passkeys.passwordless.off', 'Passwordless sign-in is off.'),
    );

  const blocked = browserProblemText(t) ?? serverProblemText(t, summary?.environment?.problem);
  const codeKind: CodeKind = summary?.authenticator_enrolled ? 'authenticator' : 'backup';
  const allowCode = Boolean(summary?.authenticator_enrolled || (summary?.backup_codes_left ?? 0) > 0);

  if (shownCodes) {
    return (
      <BackupCodesPanel
        codes={shownCodes}
        onDone={() => setShownCodes(null)}
        warning={t(
          'passkeys.backupCodes.warning',
          'These one-time backup codes will not be shown again. Save them in a password manager or print them. Each code works once if you cannot use your passkeys.',
        )}
      />
    );
  }

  return (
    <Card variant="outlined" sx={{ mb: 3 }} data-testid="passkeys-card">
      <CardContent>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}>
          <FingerprintIcon color="primary" />
          <Typography variant="h6">{t('passkeys.title', 'Passkeys and security keys')}</Typography>
        </Stack>
        <Typography variant="body2" sx={{ color: 'text.secondary', mb: 1 }}>
          {t(
            'passkeys.intro',
            "A passkey signs you in with your device's fingerprint, face or PIN, or with a security key. It only works on this server's own address, so a fake sign-in page cannot use it.",
          )}
        </Typography>
        {blocked && <Alert severity="warning" sx={{ mb: 1 }} data-testid="passkeys-blocked">{blocked}</Alert>}
        {error && <Alert severity="error" sx={{ mb: 1 }} data-testid="passkeys-error">{error}</Alert>}
        {notice && <Alert severity="success" sx={{ mb: 1 }}>{notice}</Alert>}
        {summary === null ? (
          !error && <CircularProgress size={24} />
        ) : (
          <>
            <RequirementNotice summary={summary} />
            <PasskeyTable
              passkeys={summary.passkeys}
              onRename={(passkey) => setDialog({ kind: 'rename', passkey })}
              onRemove={(passkey) => setDialog({ kind: 'remove', passkey })}
            />
            <Button
              variant="contained"
              disabled={busy || blocked !== null}
              onClick={() => setDialog({ kind: 'add' })}
              data-testid="passkey-add"
            >
              {t('passkeys.add.button', 'Add a passkey')}
            </Button>
            <BackupCodesLine summary={summary} busy={busy} onNew={() => setDialog({ kind: 'codes' })} />
            <PasswordlessSwitch summary={summary} busy={busy} onChange={(enabled) => void toggle(enabled)} />
          </>
        )}
      </CardContent>
      <AddPasskeyDialog
        open={dialog?.kind === 'add'}
        busy={busy}
        allowCode={allowCode}
        codeKind={codeKind}
        onCancel={() => setDialog(null)}
        onSubmit={(name, proof) => void add(name, proof)}
      />
      {dialog?.kind === 'rename' && (
        <RenamePasskeyDialog
          open
          initial={dialog.passkey.name}
          busy={busy}
          onCancel={() => setDialog(null)}
          onSubmit={(name) => void rename(dialog.passkey, name)}
        />
      )}
      {dialog?.kind === 'remove' && (
        <RemovePasskeyDialog
          open
          name={dialog.passkey.name}
          busy={busy}
          allowCode={allowCode}
          codeKind={codeKind}
          onCancel={() => setDialog(null)}
          onSubmit={(proof) => void remove(dialog.passkey, proof)}
        />
      )}
      <NewBackupCodesDialog
        open={dialog?.kind === 'codes'}
        busy={busy}
        allowCode={allowCode}
        onCancel={() => setDialog(null)}
        onSubmit={(proof) => void newCodes(proof)}
      />
    </Card>
  );
};

export default PasskeysCard;
