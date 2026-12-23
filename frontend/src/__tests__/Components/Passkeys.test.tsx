// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { vi, beforeEach, describe, test, expect } from 'vitest';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (k: string, f?: string, o?: Record<string, unknown>) =>
      (f || k).replaceAll(/\{\{(\w+)\}\}/g, (_m: string, n: string) => String(o?.[n] ?? '')),
    i18n: { language: 'en' },
  }),
}));

vi.mock('../../Services/api', () => ({ default: { post: vi.fn() } }));

vi.mock('../../Services/passkeys', async (importOriginal) => {
  const real = await importOriginal<typeof import('../../Services/passkeys')>();
  return {
    ...real,
    browserProblem: vi.fn(() => null),
    conditionalUiAvailable: vi.fn(() => Promise.resolve(false)),
    getPasskeys: vi.fn(),
    getPasskeyEnvironment: vi.fn(),
    registerPasskey: vi.fn(),
    regeneratePasskeyBackupCodes: vi.fn(),
    renamePasskey: vi.fn(),
    removePasskey: vi.fn(),
    setPasswordless: vi.fn(),
    signInWithPasskey: vi.fn(),
    signInWithPasskeySecondFactor: vi.fn(),
    getPasskeySettings: vi.fn(),
    updatePasskeySettings: vi.fn(),
    getSignInFactors: vi.fn(),
    resetSignInFactors: vi.fn(),
  };
});

vi.mock('../../Services/permissions', () => ({
  hasPermission: vi.fn(() => Promise.resolve(true)),
  SecurityRoles: { EDIT_USER_SECURITY_ROLES: 'e', VIEW_USER_SECURITY_ROLES: 'v' },
}));

import api from '../../Services/api';
import * as pk from '../../Services/passkeys';
import PasskeysCard from '../../Components/Passkeys/PasskeysCard';
import MfaChallenge from '../../Components/Login/MfaChallenge';
import PasskeySignIn from '../../Components/Login/PasskeySignIn';
import PasskeyPolicySettings from '../../Components/Passkeys/PasskeyPolicySettings';

const m = (fn: unknown) => fn as ReturnType<typeof vi.fn>;

const passkey = (over: Partial<pk.Passkey> = {}): pk.Passkey => ({
  id: 'p1',
  name: 'Work laptop',
  created_at: '2026-12-01T10:00:00',
  last_used_at: null,
  transports: [],
  aaguid: null,
  attestation_format: null,
  backup_eligible: false,
  backed_up: false,
  discoverable: true,
  disabled_at: null,
  disabled_reason: null,
  ...over,
});

const summary = (over: Partial<pk.PasskeySummary> = {}): pk.PasskeySummary => ({
  passkeys: [passkey()],
  environment: { available: true, problem: null, rp_id: 'h', origin: 'https://h' },
  passwordless: { policy: 'allowed', preference: false, enabled: false },
  phishing_resistant: { in_scope: false, deadline: null, satisfied: true },
  authenticator_enrolled: true,
  backup_codes_left: 8,
  has_password: true,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  m(pk.browserProblem).mockReturnValue(null);
  m(pk.conditionalUiAvailable).mockResolvedValue(false);
});

describe('PasskeysCard', () => {
  test('lists passkeys with created and last-used dates', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary());
    render(<PasskeysCard />);
    expect(await screen.findByText('Work laptop')).toBeInTheDocument();
    expect(screen.getByText('Not used yet')).toBeInTheDocument();
  });

  test('adding asks for a name and proof, then registers', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary({ passkeys: [] }));
    m(pk.registerPasskey).mockResolvedValue({ passkey: passkey(), backupCodes: null });
    render(<PasskeysCard />);
    fireEvent.click(await screen.findByTestId('passkey-add'));
    fireEvent.change(screen.getByLabelText('Name (for example, Work laptop)'), { target: { value: 'Key' } });
    fireEvent.change(screen.getByLabelText('Your current password'), { target: { value: 'pw' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-add-confirm'));
    });
    expect(pk.registerPasskey).toHaveBeenCalledWith('Key', { password: 'pw' });
    expect(await screen.findByText('Passkey added.')).toBeInTheDocument();
  });

  test('removal can use a code instead of the password', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary());
    m(pk.removePasskey).mockResolvedValue(undefined);
    render(<PasskeysCard />);
    fireEvent.click(await screen.findByText('Remove'));
    fireEvent.click(screen.getByText('Use a code from your authenticator app instead'));
    fireEvent.change(screen.getByLabelText('Code from your authenticator app, or a backup code'), {
      target: { value: '123456' },
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-remove-confirm'));
    });
    expect(pk.removePasskey).toHaveBeenCalledWith('p1', { code: '123456' });
  });

  test("shows the server's reason when removal is refused", async () => {
    m(pk.getPasskeys).mockResolvedValue(summary());
    m(pk.removePasskey).mockRejectedValue({ response: { data: { detail: 'Register another passkey first.' } } });
    render(<PasskeysCard />);
    fireEvent.click(await screen.findByText('Remove'));
    fireEvent.change(screen.getByLabelText('Your current password'), { target: { value: 'pw' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-remove-confirm'));
    });
    expect(await screen.findByTestId('passkeys-error')).toHaveTextContent('Register another passkey first.');
  });

  test('explains an insecure page and disables adding', async () => {
    m(pk.browserProblem).mockReturnValue('insecure');
    m(pk.getPasskeys).mockResolvedValue(summary());
    render(<PasskeysCard />);
    expect(await screen.findByTestId('passkeys-blocked')).toHaveTextContent('not a secure context');
    expect(screen.getByTestId('passkey-add')).toBeDisabled();
  });

  test('explains a server address that cannot carry passkeys', async () => {
    m(pk.getPasskeys).mockResolvedValue(
      summary({ environment: { available: false, problem: 'ip_address', rp_id: '', origin: '' } }),
    );
    render(<PasskeysCard />);
    expect(await screen.findByTestId('passkeys-blocked')).toHaveTextContent('IP address');
  });

  test('warns about the requirement deadline and marks a disabled clone', async () => {
    m(pk.getPasskeys).mockResolvedValue(
      summary({
        passkeys: [passkey({ disabled_at: '2026-12-02T00:00:00', disabled_reason: 'cloned' })],
        phishing_resistant: { in_scope: true, deadline: '2026-12-30T00:00:00', satisfied: false },
      }),
    );
    render(<PasskeysCard />);
    expect(await screen.findByTestId('passkey-required-notice')).toBeInTheDocument();
    expect(screen.getByText('Disabled: a copy of this key was detected')).toBeInTheDocument();
  });

  test('the passwordless switch follows the policy', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary());
    m(pk.setPasswordless).mockResolvedValue(summary());
    render(<PasskeysCard />);
    const toggle = await screen.findByRole('switch', { name: 'Sign in with a passkey only (passwordless)' });
    await act(async () => {
      fireEvent.click(toggle);
    });
    expect(pk.setPasswordless).toHaveBeenCalledWith(true);
  });

  test('a forbidden policy disables the switch and says why', async () => {
    m(pk.getPasskeys).mockResolvedValue(
      summary({ passwordless: { policy: 'forbidden', preference: false, enabled: false } }),
    );
    render(<PasskeysCard />);
    expect(await screen.findByText('Your administrator does not allow passwordless sign-in.')).toBeInTheDocument();
    expect(screen.getByRole('switch')).toBeDisabled();
  });
});

describe('MfaChallenge', () => {
  const props = { pendingToken: 'pend', onDone: vi.fn(), onExpired: vi.fn(), onCancel: vi.fn() };

  test('offers the passkey first and signs in with it', async () => {
    m(pk.signInWithPasskeySecondFactor).mockResolvedValue({ Authorization: 'tok', method: 'passkey' });
    render(<MfaChallenge {...props} methods={['passkey', 'totp', 'backup_code']} />);
    expect(screen.getByLabelText(/Verification code/)).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByTestId('mfa-use-passkey'));
    });
    expect(pk.signInWithPasskeySecondFactor).toHaveBeenCalledWith('pend');
    expect(props.onDone).toHaveBeenCalledWith('tok');
  });

  test('a cloned passkey shows the server reason', async () => {
    m(pk.signInWithPasskeySecondFactor).mockRejectedValue({
      response: { status: 401, data: { reason: 'passkey_cloned', detail: 'This passkey has been disabled.' } },
    });
    render(<MfaChallenge {...props} methods={['passkey']} />);
    await act(async () => {
      fireEvent.click(screen.getByTestId('mfa-use-passkey'));
    });
    expect(screen.getByTestId('mfa-passkey-error')).toHaveTextContent('This passkey has been disabled.');
    expect(screen.queryByLabelText(/Verification code/)).not.toBeInTheDocument();
  });

  test('an expired challenge goes back to the password step', async () => {
    m(pk.signInWithPasskeySecondFactor).mockRejectedValue({
      response: { status: 401, data: { reason: 'mfa_challenge_expired' } },
    });
    render(<MfaChallenge {...props} methods={['passkey']} />);
    await act(async () => {
      fireEvent.click(screen.getByTestId('mfa-use-passkey'));
    });
    expect(props.onExpired).toHaveBeenCalled();
  });

  test('backup codes only: the prompt says so and email is not offered', () => {
    render(<MfaChallenge {...props} methods={['passkey', 'backup_code']} />);
    expect(screen.getByText('If you cannot use your passkey, enter one of your backup codes.')).toBeInTheDocument();
    expect(screen.queryByText('Email me a code instead')).not.toBeInTheDocument();
  });

  test('an older server (no methods) gets the code field', async () => {
    m(api.post).mockResolvedValue({ data: { Authorization: 'tok2' } });
    render(<MfaChallenge {...props} />);
    expect(screen.queryByTestId('mfa-use-passkey')).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Verification code/), { target: { value: '123456' } });
    await act(async () => {
      fireEvent.click(screen.getByText('Verify'));
    });
    expect(props.onDone).toHaveBeenCalledWith('tok2');
  });
});

describe('PasskeySignIn', () => {
  test('hidden when the server address cannot carry passkeys', async () => {
    m(pk.getPasskeyEnvironment).mockResolvedValue({ available: false, problem: 'not_https', rp_id: '', origin: '' });
    render(<PasskeySignIn onSignedIn={vi.fn()} />);
    await waitFor(() => expect(pk.getPasskeyEnvironment).toHaveBeenCalled());
    expect(screen.queryByTestId('passkey-signin')).not.toBeInTheDocument();
  });

  test('the button signs in without a password', async () => {
    const onSignedIn = vi.fn();
    m(pk.getPasskeyEnvironment).mockResolvedValue({ available: true, problem: null, rp_id: 'h', origin: 'https://h' });
    m(pk.signInWithPasskey).mockResolvedValue({ Authorization: 'tok', userid: 'a@example.com', method: 'passkey' });
    render(<PasskeySignIn onSignedIn={onSignedIn} />);
    const button = await screen.findByTestId('passkey-signin');
    await act(async () => {
      fireEvent.click(button);
    });
    expect(pk.signInWithPasskey).toHaveBeenCalledWith(false);
    expect(onSignedIn).toHaveBeenCalledWith(expect.objectContaining({ userid: 'a@example.com' }));
  });

  test('autofill starts a conditional request when the browser supports it', async () => {
    m(pk.getPasskeyEnvironment).mockResolvedValue({ available: true, problem: null, rp_id: 'h', origin: 'https://h' });
    m(pk.conditionalUiAvailable).mockResolvedValue(true);
    m(pk.signInWithPasskey).mockReturnValue(new Promise(() => undefined));
    render(<PasskeySignIn onSignedIn={vi.fn()} />);
    await waitFor(() => expect(pk.signInWithPasskey).toHaveBeenCalledWith(true, expect.any(AbortSignal)));
  });

  test('a refused passwordless sign-in shows the reason', async () => {
    m(pk.getPasskeyEnvironment).mockResolvedValue({ available: true, problem: null, rp_id: 'h', origin: 'https://h' });
    m(pk.signInWithPasskey).mockRejectedValue({ response: { data: { detail: 'Passwordless sign-in is not allowed.' } } });
    render(<PasskeySignIn onSignedIn={vi.fn()} />);
    const button = await screen.findByTestId('passkey-signin');
    await act(async () => {
      fireEvent.click(button);
    });
    expect(screen.getByTestId('passkey-signin-error')).toHaveTextContent('Passwordless sign-in is not allowed.');
  });
});

describe('PasskeyPolicySettings', () => {
  const settings: pk.PasskeySettings = {
    phishing_resistant_scope: 'off',
    phishing_resistant_grace_days: 14,
    phishing_resistant_since: null,
    passwordless_policy: 'allowed',
    tenant_id: null,
    tenant_passwordless_policy: null,
    environment: { available: true, problem: null, rp_id: 'h', origin: 'https://h' },
  };

  test('saves the policy without a tenant override when there is no tenant', async () => {
    m(pk.getPasskeySettings).mockResolvedValue(settings);
    m(pk.updatePasskeySettings).mockResolvedValue({ ...settings, phishing_resistant_grace_days: 7 });
    m(pk.getSignInFactors).mockResolvedValue([]);
    render(<PasskeyPolicySettings />);
    const grace = await screen.findByLabelText('Grace period to register a passkey (days)');
    fireEvent.change(grace, { target: { value: '7' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-policy-save'));
    });
    const patch = m(pk.updatePasskeySettings).mock.calls[0][0];
    expect(patch.phishing_resistant_grace_days).toBe(7);
    expect(patch).not.toHaveProperty('tenant_passwordless_policy');
    expect(await screen.findByText('Passkey policy saved.')).toBeInTheDocument();
  });

  test('reports factors per user and resets one', async () => {
    m(pk.getPasskeySettings).mockResolvedValue({ ...settings, tenant_id: 't1', tenant_passwordless_policy: 'forbidden' });
    m(pk.getSignInFactors).mockResolvedValue([
      {
        user_id: 'u1',
        userid: 'admin@example.com',
        is_admin: true,
        active: true,
        single_sign_on: false,
        password: true,
        authenticator_app: true,
        backup_codes_left: 8,
        passkeys: 0,
        passwordless: false,
        phishing_resistant_required: true,
        phishing_resistant_deadline: '2026-12-30T00:00:00',
        phishing_resistant_ok: false,
      },
    ]);
    m(pk.resetSignInFactors).mockResolvedValue(undefined);
    render(<PasskeyPolicySettings />);
    expect(await screen.findByText('admin@example.com')).toBeInTheDocument();
    expect(screen.getByText('Yes (8 backup codes left)')).toBeInTheDocument();
    expect(screen.getByLabelText('Passwordless sign-in for this tenant')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Reset sign-in factors', { selector: 'button' }));
    await act(async () => {
      fireEvent.click(screen.getByText('Reset', { selector: 'button' }));
    });
    expect(pk.resetSignInFactors).toHaveBeenCalledWith('u1');
  });
});

describe('Passkey backup codes', () => {
  test('the first passkey shows its backup codes once, then the card', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary({ passkeys: [], authenticator_enrolled: false, backup_codes_left: 0 }));
    m(pk.registerPasskey).mockResolvedValue({ passkey: passkey(), backupCodes: ['AAAA-BBBB', 'CCCC-DDDD'] });
    render(<PasskeysCard />);
    fireEvent.click(await screen.findByTestId('passkey-add'));
    fireEvent.change(screen.getByLabelText('Name (for example, Work laptop)'), { target: { value: 'Key' } });
    fireEvent.change(screen.getByLabelText('Your current password'), { target: { value: 'pw' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-add-confirm'));
    });
    expect(await screen.findByTestId('backup-codes-panel')).toBeInTheDocument();
    expect(screen.getByText('AAAA-BBBB')).toBeInTheDocument();
    expect(screen.getByText(/if you cannot use your passkeys/)).toBeInTheDocument();
    const done = screen.getByRole('button', { name: 'Done' });
    expect(done).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(done);
    expect(await screen.findByTestId('passkeys-card')).toBeInTheDocument();
    expect(screen.queryByText('AAAA-BBBB')).not.toBeInTheDocument();
  });

  test('a passkey user without an authenticator app sees the codes left and can renew them', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary({ authenticator_enrolled: false, backup_codes_left: 2 }));
    m(pk.regeneratePasskeyBackupCodes).mockResolvedValue(['EEEE-FFFF']);
    render(<PasskeysCard />);
    expect(await screen.findByText('Backup codes left: 2')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('passkey-new-codes'));
    fireEvent.click(screen.getByText('Use a backup code instead'));
    fireEvent.change(screen.getByLabelText('One of your backup codes'), { target: { value: 'AAAA-BBBB' } });
    await act(async () => {
      fireEvent.click(screen.getByTestId('passkey-new-codes-confirm'));
    });
    expect(pk.regeneratePasskeyBackupCodes).toHaveBeenCalledWith({ code: 'AAAA-BBBB' });
    expect(await screen.findByText('EEEE-FFFF')).toBeInTheDocument();
  });

  test('a user with an authenticator app gets no separate passkey codes line', async () => {
    m(pk.getPasskeys).mockResolvedValue(summary());
    render(<PasskeysCard />);
    await screen.findByText('Work laptop');
    expect(screen.queryByTestId('passkey-backup-codes')).not.toBeInTheDocument();
  });

  test('the second step without an authenticator app offers backup and emailed codes', async () => {
    render(
      <MfaChallenge
        pendingToken="pend"
        methods={['passkey', 'backup_code', 'email_otp']}
        onDone={vi.fn()}
        onExpired={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(
      screen.getByText('If you cannot use your passkey, enter one of your backup codes, or have a code sent to you by email.'),
    ).toBeInTheDocument();
  });
});
