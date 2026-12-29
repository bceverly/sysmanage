// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The Profile page's passkey dialogs: add (name + proof), rename, remove
 * (proof).  "Proof" is the account password, or a code from the
 * authenticator app or a backup code: adding a passkey gives the account a
 * new way in, and removing one takes a factor away, so both need the same
 * proof as replacing the authenticator app.
 */

import React, { useState } from 'react';
import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Link,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import type { Proof } from '../../Services/passkeys';

/** Which codes the account has: the authenticator app's (and its backup
 *  codes), or only the backup codes issued with a passkey. */
export type CodeKind = 'authenticator' | 'backup';

interface ProofFieldsProps {
  proof: Proof;
  onChange: (proof: Proof) => void;
  allowCode: boolean;
  codeKind?: CodeKind;
}

/** The password field, with a switch to a code from another factor. */
export const ProofFields: React.FC<ProofFieldsProps> = ({ proof, onChange, allowCode, codeKind = 'authenticator' }) => {
  const { t } = useTranslation();
  const backupOnly = codeKind === 'backup';
  const [useCode, setUseCode] = useState(false);
  const toggle = () => {
    setUseCode(!useCode);
    onChange({});
  };
  return (
    <>
      {useCode ? (
        <TextField
          fullWidth
          margin="dense"
          id="passkey-proof-code"
          label={
            backupOnly
              ? t('passkeys.proof.backupCodeLabel', 'One of your backup codes')
              : t('passkeys.proof.codeLabel', 'Code from your authenticator app, or a backup code')
          }
          value={proof.code ?? ''}
          autoComplete="one-time-code"
          onChange={(e) => onChange({ code: e.target.value })}
        />
      ) : (
        <TextField
          fullWidth
          margin="dense"
          id="passkey-proof-password"
          type="password"
          label={t('passkeys.proof.passwordLabel', 'Your current password')}
          value={proof.password ?? ''}
          autoComplete="current-password"
          onChange={(e) => onChange({ password: e.target.value })}
        />
      )}
      {allowCode && (
        <Link component="button" type="button" variant="body2" onClick={toggle}>
          {useCode && t('passkeys.proof.usePassword', 'Use your password instead')}
          {!useCode && backupOnly && t('passkeys.proof.useBackupCode', 'Use a backup code instead')}
          {!useCode && !backupOnly && t('passkeys.proof.useCode', 'Use a code from your authenticator app instead')}
        </Link>
      )}
    </>
  );
};

const hasProof = (proof: Proof): boolean => Boolean(proof.password?.trim() || proof.code?.trim());

interface AddDialogProps {
  open: boolean;
  busy: boolean;
  allowCode: boolean;
  codeKind?: CodeKind;
  onCancel: () => void;
  onSubmit: (name: string, proof: Proof) => void;
}

export const AddPasskeyDialog: React.FC<AddDialogProps> = ({ open, busy, allowCode, codeKind, onCancel, onSubmit }) => {
  const { t } = useTranslation();
  const [name, setName] = useState('');
  const [proof, setProof] = useState<Proof>({});
  const close = () => {
    setName('');
    setProof({});
    onCancel();
  };
  const ready = name.trim() !== '' && hasProof(proof) && !busy;
  return (
    <Dialog open={open} onClose={close} fullWidth maxWidth="xs">
      <DialogTitle>{t('passkeys.add.title', 'Add a passkey')}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 1 }}>
          {t(
            'passkeys.add.body',
            'Name it after the device or key, so you can tell your passkeys apart. Then confirm it is you; your browser will ask you to unlock the device or touch the key.',
          )}
        </Typography>
        <TextField
          fullWidth
          margin="dense"
          id="passkey-name"
          label={t('passkeys.add.nameLabel', 'Name (for example, Work laptop)')}
          value={name}
          onChange={(e) => setName(e.target.value)}
          slotProps={{
            htmlInput: { maxLength: 100 }
          }}
        />
        <ProofFields proof={proof} onChange={setProof} allowCode={allowCode} codeKind={codeKind} />
      </DialogContent>
      <DialogActions>
        <Button onClick={close}>{t('common.cancel', 'Cancel')}</Button>
        <Button
          variant="contained"
          disabled={!ready}
          onClick={() => {
            onSubmit(name.trim(), proof);
            setProof({});
          }}
          data-testid="passkey-add-confirm"
        >
          {t('passkeys.add.confirm', 'Create passkey')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

interface RenameDialogProps {
  open: boolean;
  initial: string;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (name: string) => void;
}

export const RenamePasskeyDialog: React.FC<RenameDialogProps> = ({ open, initial, busy, onCancel, onSubmit }) => {
  const { t } = useTranslation();
  const [name, setName] = useState(initial);
  return (
    <Dialog open={open} onClose={onCancel} fullWidth maxWidth="xs">
      <DialogTitle>{t('passkeys.rename.title', 'Rename passkey')}</DialogTitle>
      <DialogContent>
        <TextField
          fullWidth
          margin="dense"
          id="passkey-rename"
          label={t('passkeys.rename.label', 'Name')}
          value={name}
          onChange={(e) => setName(e.target.value)}
          slotProps={{
            htmlInput: { maxLength: 100 }
          }}
        />
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel}>{t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" disabled={busy || name.trim() === ''} onClick={() => onSubmit(name.trim())}>
          {t('passkeys.rename.confirm', 'Save name')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

interface RemoveDialogProps {
  open: boolean;
  name: string;
  busy: boolean;
  allowCode: boolean;
  codeKind?: CodeKind;
  onCancel: () => void;
  onSubmit: (proof: Proof) => void;
}

export const RemovePasskeyDialog: React.FC<RemoveDialogProps> = ({ open, name, busy, allowCode, codeKind, onCancel, onSubmit }) => {
  const { t } = useTranslation();
  const [proof, setProof] = useState<Proof>({});
  const close = () => {
    setProof({});
    onCancel();
  };
  return (
    <Dialog open={open} onClose={close} fullWidth maxWidth="xs">
      <DialogTitle>{t('passkeys.remove.title', 'Remove passkey')}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 1 }}>
          {t(
            'passkeys.remove.body',
            'Remove "{{name}}"? It will no longer sign in to this account, and your other sessions will be signed out. Confirm it is you first.',
            { name },
          )}
        </Typography>
        <ProofFields proof={proof} onChange={setProof} allowCode={allowCode} codeKind={codeKind} />
      </DialogContent>
      <DialogActions>
        <Button onClick={close}>{t('common.cancel', 'Cancel')}</Button>
        <Button
          color="error"
          variant="contained"
          disabled={busy || !hasProof(proof)}
          onClick={() => {
            onSubmit(proof);
            setProof({});
          }}
          data-testid="passkey-remove-confirm"
        >
          {t('passkeys.remove.confirm', 'Remove passkey')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

interface NewCodesDialogProps {
  open: boolean;
  busy: boolean;
  allowCode: boolean;
  onCancel: () => void;
  onSubmit: (proof: Proof) => void;
}

/** A new set of backup codes for a passkey user (the old set stops working). */
export const NewBackupCodesDialog: React.FC<NewCodesDialogProps> = ({ open, busy, allowCode, onCancel, onSubmit }) => {
  const { t } = useTranslation();
  const [proof, setProof] = useState<Proof>({});
  const close = () => {
    setProof({});
    onCancel();
  };
  return (
    <Dialog open={open} onClose={close} fullWidth maxWidth="xs">
      <DialogTitle>{t('passkeys.backupCodes.newTitle', 'New backup codes')}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 1 }}>
          {t(
            'passkeys.backupCodes.newBody',
            'You will get a new set of backup codes, and the codes you have now will stop working. Confirm it is you first.',
          )}
        </Typography>
        <ProofFields proof={proof} onChange={setProof} allowCode={allowCode} codeKind="backup" />
      </DialogContent>
      <DialogActions>
        <Button onClick={close}>{t('common.cancel', 'Cancel')}</Button>
        <Button
          variant="contained"
          disabled={busy || !hasProof(proof)}
          onClick={() => {
            onSubmit(proof);
            setProof({});
          }}
          data-testid="passkey-new-codes-confirm"
        >
          {t('passkeys.backupCodes.newConfirm', 'Get new codes')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};
