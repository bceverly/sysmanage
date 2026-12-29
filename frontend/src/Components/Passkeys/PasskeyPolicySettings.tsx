// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Settings > Authentication: the passkey policy.
 *
 * * Phishing-resistant MFA: require a passkey for administrators or for
 *   everyone, after a grace period (like the MFA requirement).  Switching it
 *   on, or widening it, starts the grace period from now.
 * * Passwordless sign-in: allowed (each user opts in), required (on for
 *   everyone) or forbidden; in multi-tenant mode the selected tenant can
 *   override the server's choice for its own users.
 *
 * Below it, the sign-in factor report (SignInFactorsTable).
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';

import {
  getPasskeySettings,
  type PasskeySettings,
  updatePasskeySettings,
} from '../../Services/passkeys';
import { hasPermission, SecurityRoles } from '../../Services/permissions';
import { serverProblemText } from './passkeyText';
import SignInFactorsTable from './SignInFactorsTable';

type Draft = Pick<
  PasskeySettings,
  'phishing_resistant_scope' | 'phishing_resistant_grace_days' | 'passwordless_policy' | 'tenant_passwordless_policy'
>;

const toDraft = (s: PasskeySettings): Draft => ({
  phishing_resistant_scope: s.phishing_resistant_scope,
  phishing_resistant_grace_days: s.phishing_resistant_grace_days,
  passwordless_policy: s.passwordless_policy,
  tenant_passwordless_policy: s.tenant_passwordless_policy,
});

const PolicyFields: React.FC<{
  draft: Draft;
  canEdit: boolean;
  hasTenant: boolean;
  onChange: (draft: Draft) => void;
}> = ({ draft, canEdit, hasTenant, onChange }) => {
  const { t } = useTranslation();
  return (
    <Stack spacing={2} sx={{ maxWidth: 520 }}>
      <FormControl size="small" disabled={!canEdit}>
        <InputLabel id="passkey-scope-label">{t('passkeys.policy.scopeLabel', 'Require phishing-resistant MFA (passkeys)')}</InputLabel>
        <Select
          labelId="passkey-scope-label"
          id="passkey-scope"
          label={t('passkeys.policy.scopeLabel', 'Require phishing-resistant MFA (passkeys)')}
          value={draft.phishing_resistant_scope}
          onChange={(e) => onChange({ ...draft, phishing_resistant_scope: e.target.value as Draft['phishing_resistant_scope'] })}
        >
          <MenuItem value="off">{t('passkeys.policy.scopeOff', 'Not required')}</MenuItem>
          <MenuItem value="admins">{t('passkeys.policy.scopeAdmins', 'For administrators')}</MenuItem>
          <MenuItem value="everyone">{t('passkeys.policy.scopeEveryone', 'For everyone')}</MenuItem>
        </Select>
      </FormControl>
      <TextField
        size="small"
        type="number"
        id="passkey-grace"
        disabled={!canEdit}
        label={t('passkeys.policy.graceLabel', 'Grace period to register a passkey (days)')}
        value={draft.phishing_resistant_grace_days}
        onChange={(e) => onChange({ ...draft, phishing_resistant_grace_days: Number(e.target.value) })}
        slotProps={{
          htmlInput: { min: 0, max: 365 }
        }}
      />
      <FormControl size="small" disabled={!canEdit}>
        <InputLabel id="passwordless-label">{t('passkeys.policy.passwordlessLabel', 'Passwordless sign-in')}</InputLabel>
        <Select
          labelId="passwordless-label"
          id="passwordless-policy"
          label={t('passkeys.policy.passwordlessLabel', 'Passwordless sign-in')}
          value={draft.passwordless_policy}
          onChange={(e) => onChange({ ...draft, passwordless_policy: e.target.value as Draft['passwordless_policy'] })}
        >
          <MenuItem value="allowed">{t('passkeys.policy.allowed', 'Allowed: each user chooses')}</MenuItem>
          <MenuItem value="required">{t('passkeys.policy.required', 'On for everyone')}</MenuItem>
          <MenuItem value="forbidden">{t('passkeys.policy.forbidden', 'Not allowed')}</MenuItem>
        </Select>
      </FormControl>
      {hasTenant && (
        <FormControl size="small" disabled={!canEdit}>
          <InputLabel id="tenant-passwordless-label">{t('passkeys.policy.tenantLabel', 'Passwordless sign-in for this tenant')}</InputLabel>
          <Select
            labelId="tenant-passwordless-label"
            id="tenant-passwordless-policy"
            label={t('passkeys.policy.tenantLabel', 'Passwordless sign-in for this tenant')}
            value={draft.tenant_passwordless_policy ?? 'inherit'}
            onChange={(e) => onChange({ ...draft, tenant_passwordless_policy: e.target.value as Draft['tenant_passwordless_policy'] })}
          >
            <MenuItem value="inherit">{t('passkeys.policy.inherit', 'Same as the server')}</MenuItem>
            <MenuItem value="allowed">{t('passkeys.policy.allowed', 'Allowed: each user chooses')}</MenuItem>
            <MenuItem value="required">{t('passkeys.policy.required', 'On for everyone')}</MenuItem>
            <MenuItem value="forbidden">{t('passkeys.policy.forbidden', 'Not allowed')}</MenuItem>
          </Select>
        </FormControl>
      )}
    </Stack>
  );
};

const PasskeyPolicySettings: React.FC = () => {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<PasskeySettings | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [canEdit, setCanEdit] = useState(false);
  const [canView, setCanView] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    void (async () => {
      try {
        setCanEdit(await hasPermission(SecurityRoles.EDIT_USER_SECURITY_ROLES));
        setCanView(await hasPermission(SecurityRoles.VIEW_USER_SECURITY_ROLES));
      } catch {
        // Permissions unknown: show the policy read-only, without the report.
      }
      try {
        const loaded = await getPasskeySettings();
        setSettings(loaded);
        setDraft(toDraft(loaded));
      } catch {
        setMessage({ ok: false, text: t('passkeys.policy.loadError', 'Could not load the passkey policy.') });
      }
    })();
    // Mount-only: the load functions are stable for the component's life.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setMessage(null);
    try {
      const patch: Partial<PasskeySettings> = { ...draft };
      if (!settings?.tenant_id) delete patch.tenant_passwordless_policy;
      const saved = await updatePasskeySettings(patch);
      setSettings(saved);
      setDraft(toDraft(saved));
      setMessage({ ok: true, text: t('passkeys.policy.saved', 'Passkey policy saved.') });
    } catch {
      setMessage({ ok: false, text: t('passkeys.policy.saveError', 'Could not save the passkey policy.') });
    } finally {
      setSaving(false);
    }
  };

  const problem = serverProblemText(t, settings?.environment?.problem);
  return (
    <Box sx={{ mt: 3 }} data-testid="passkey-policy-settings">
      <Card variant="outlined">
        <CardContent>
          <Typography variant="h6" gutterBottom>{t('passkeys.policy.title', 'Passkeys')}</Typography>
          <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
            {t(
              'passkeys.policy.intro',
              'Codes from an authenticator app or email can be relayed by a fake sign-in page. A passkey only works on this server\'s own address, so requiring one stops that kind of phishing. Users who sign in through single sign-on are not affected: their identity provider\'s own MFA applies.',
            )}
          </Typography>
          {problem && <Alert severity="warning" sx={{ mb: 2 }}>{problem}</Alert>}
          {message && <Alert severity={message.ok ? 'success' : 'error'} sx={{ mb: 2 }}>{message.text}</Alert>}
          {draft && (
            <>
              <PolicyFields draft={draft} canEdit={canEdit} hasTenant={Boolean(settings?.tenant_id)} onChange={setDraft} />
              {canEdit && (
                <Button variant="contained" sx={{ mt: 2 }} disabled={saving} onClick={() => void save()} data-testid="passkey-policy-save">
                  {t('passkeys.policy.save', 'Save passkey policy')}
                </Button>
              )}
            </>
          )}
        </CardContent>
      </Card>
      {canView && <SignInFactorsTable canReset={canEdit} />}
    </Box>
  );
};

export default PasskeyPolicySettings;
