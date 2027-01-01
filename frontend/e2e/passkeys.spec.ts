// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Passkeys end to end, with Chromium's virtual authenticator (CDP
 * ``WebAuthn.addVirtualAuthenticator``) standing in for a platform
 * authenticator (and a USB security key without discoverable credentials):
 * register, the passkey as the second factor, passwordless
 * sign-in, removal, the phishing-resistant policy, a cloned key (signature
 * counter gone backwards) and a wrong origin.
 *
 * The console is opened as http://localhost:<port>: a relying party ID must
 * be a host name, and localhost is a secure context over plain HTTP.  The
 * browser maps localhost to 127.0.0.1 (never ::1, see the IPv4 pinning in
 * tests/ui/ui_stack.py), and tests/ui/e2e_run.py sets the server's public
 * address to the same URL.  Against a server whose public address is
 * anything else (a manual run), the suite skips itself.
 *
 * Lab mode (HTTPS, a real host name): run the stack with the server's public
 * address set to that URL, put a TLS front on the WebUI, and set
 * PASSKEY_E2E_BASE_URL=https://<host>:<port>, PASSKEY_E2E_API_URL=<the
 * plain WebUI URL> and PASSKEY_E2E_CHROME_ARGS="--host-resolver-rules=MAP
 * <host> 127.0.0.1 --ignore-certificate-errors-spki-list=<leaf SPKI hash>".
 *
 * Each test signs in as its own throwaway user (e2e-test-*@example.com,
 * removed by global-teardown).  The file runs serially because the policy
 * test changes a server-wide setting.
 */

import { test, expect, type APIRequestContext, type CDPSession, type Page } from '@playwright/test';

// A lab run over HTTPS with a real host name sets PASSKEY_E2E_BASE_URL (the
// console as the browser opens it), PASSKEY_E2E_API_URL (where this file's
// own API calls go) and PASSKEY_E2E_CHROME_ARGS (the browser's host mapping
// and certificate trust); see "Lab mode" in the header above.
const BASE =
  process.env.PASSKEY_E2E_BASE_URL ||
  (process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:3000').replace('127.0.0.1', 'localhost');
const API = process.env.PASSKEY_E2E_API_URL || BASE;
const CHROME_ARGS = process.env.PASSKEY_E2E_CHROME_ARGS
  ? process.env.PASSKEY_E2E_CHROME_ARGS.split(/ (?=--)/).filter(Boolean)
  : ['--host-resolver-rules=MAP localhost 127.0.0.1'];
const ADMIN = process.env.TEST_USERNAME || 'e2e-test@sysmanage.org';
const ADMIN_PASSWORD = process.env.TEST_PASSWORD || 'E2ETestPassword123!';
const PASSWORD = 'Passkey-E2E-Password-1!';

test.describe.configure({ mode: 'serial' });
test.use({
  baseURL: BASE,
  storageState: { cookies: [], origins: [] },
  launchOptions: { args: CHROME_ARGS },
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const adminToken = async (request: APIRequestContext): Promise<string> => {
  const response = await request.post(`${API}/api/v1/login`, { data: { userid: ADMIN, password: ADMIN_PASSWORD } });
  expect(response.ok()).toBeTruthy();
  return (await response.json()).Authorization;
};

const newUser = async (request: APIRequestContext): Promise<string> => {
  // randomUUID, not Math.random: the address becomes a sign-in identity.
  const email = `e2e-test-pk-${Date.now()}-${crypto.randomUUID().slice(0, 8)}@example.com`;
  const token = await adminToken(request);
  const response = await request.post(`${API}/api/v1/user`, {
    headers: { Authorization: `Bearer ${token}` },
    data: { active: true, userid: email, password: PASSWORD, first_name: 'Passkey', last_name: 'E2E' },
  });
  expect(response.ok(), `create ${email}: ${response.status()} ${await response.text()}`).toBeTruthy();
  return email;
};

const setPolicy = async (request: APIRequestContext, patch: Record<string, unknown>) => {
  const token = await adminToken(request);
  const response = await request.put(`${API}/api/settings/passkeys`, {
    headers: { Authorization: `Bearer ${token}` },
    data: patch,
  });
  expect(response.ok()).toBeTruthy();
};

/** A platform authenticator by default (Windows Hello, Touch ID); pass
 *  ``{ transport: 'usb', hasResidentKey: false }`` for a roaming security key
 *  that keeps no discoverable credentials. */
const virtualAuthenticator = async (
  page: Page,
  overrides: { transport?: 'internal' | 'usb' | 'nfc' | 'ble'; hasResidentKey?: boolean } = {},
): Promise<{ cdp: CDPSession; id: string }> => {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('WebAuthn.enable');
  const { authenticatorId } = await cdp.send('WebAuthn.addVirtualAuthenticator', {
    options: {
      protocol: 'ctap2',
      transport: 'internal',
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
      ...overrides,
    },
  });
  return { cdp, id: authenticatorId };
};

const passwordStep = async (page: Page, email: string) => {
  await page.goto('/login');
  await page.fill('#userid', email);
  await page.click('button[type="submit"]');
  await page.locator('#password').waitFor({ state: 'visible', timeout: 20000 });
  await page.fill('#password', PASSWORD);
  await page.click('button[type="submit"]');
};

// The URL of each page's latest full load.  A finished sign-in moves the
// console to / and then reloads it (Login.tsx finishLogin): the URL leaves
// /login before that reload, so a navigation started in between is cut off
// by it (flakes seen 2026-12-31).  Signed in = the reload has landed.
const lastLoad = new WeakMap<Page, string>();
test.beforeEach(({ page }) => {
  page.on('load', () => lastLoad.set(page, page.url()));
});

const signedIn = async (page: Page) => {
  await expect(page).not.toHaveURL(/\/login/, { timeout: 20000 });
  await expect.poll(() => lastLoad.get(page) ?? '/login', { timeout: 20000 }).not.toMatch(/\/login/);
  await page.waitForLoadState('domcontentloaded');
};

const signOut = async (page: Page) => {
  // Right after a sign-in the console may still be moving on from /login,
  // and a navigation destroys the page's context under page.evaluate (a
  // flake seen 2026-12-24): wait for the page, and try again after one.
  for (let attempt = 1; ; attempt += 1) {
    try {
      await page.waitForLoadState('domcontentloaded');
      await page.evaluate(() => {
        localStorage.clear();
        sessionStorage.clear();
      });
      break;
    } catch (error) {
      if (attempt >= 3 || !String(error).includes('Execution context was destroyed')) throw error;
    }
  }
  await page.context().clearCookies();
};

const openSecurityTab = async (page: Page) => {
  // Right after a sign-in the console may still be redirecting to its home
  // page, which interrupts this navigation; and on a cold first load the
  // Profile page can render its tabs before it has finished loading, so an
  // early click is lost (the Account tab stays selected).  Both seen
  // 2026-12-31: navigate and click again until the Security tab is on.
  const tab = page.getByRole('tab', { name: 'Security Information' });
  await expect(async () => {
    if (!new URL(page.url()).pathname.startsWith('/profile')) await page.goto('/profile');
    await tab.click({ timeout: 5000 });
    await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 2000 });
    await expect(page.getByTestId('passkeys-card')).toBeVisible({ timeout: 5000 });
  }).toPass({ timeout: 30000 });
};

/** Adds a passkey; the account's first one comes with backup codes, shown
 *  once in the "Save your backup codes" panel: they are returned. */
const addPasskey = async (page: Page, name: string): Promise<string[]> => {
  await openSecurityTab(page);
  await page.getByTestId('passkey-add').click();
  await page.locator('#passkey-name').fill(name);
  await page.locator('#passkey-proof-password').fill(PASSWORD);
  await page.getByTestId('passkey-add-confirm').click();
  const panel = page.getByTestId('backup-codes-panel');
  const row = page.getByTestId('passkey-row').filter({ hasText: name });
  await expect(panel.or(row)).toBeVisible();
  let codes: string[] = [];
  if (await panel.isVisible()) {
    codes = (await panel.locator('div').filter({ hasText: /^[A-Z0-9]{4}-[A-Z0-9]{4}$/ }).allTextContents()).map((c) =>
      c.trim(),
    );
    await panel.getByRole('checkbox').check();
    await panel.getByRole('button', { name: 'Done' }).click();
  }
  await expect(row).toBeVisible();
  return codes;
};

/** A user with one passkey, signed out again, the authenticator still attached. */
const userWithPasskey = async (page: Page, request: APIRequestContext) => {
  const email = await newUser(request);
  const authenticator = await virtualAuthenticator(page);
  await passwordStep(page, email);
  await signedIn(page);
  const backupCodes = await addPasskey(page, 'Virtual key');
  return { email, backupCodes, ...authenticator };
};

test.beforeAll(async ({ request }) => {
  const response = await request.get(`${API}/api/auth/passkeys/environment`);
  const environment = response.ok() ? await response.json() : {};
  test.skip(
    environment.rp_id !== new URL(BASE).hostname,
    "the server's public address is not http://localhost:<port> (run through make test-e2e)",
  );
});

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test('register a passkey from the Profile page', async ({ page, request }) => {
  const { cdp, id, backupCodes } = await userWithPasskey(page, request);
  const row = page.getByTestId('passkey-row').filter({ hasText: 'Virtual key' });
  await expect(row).toContainText('Not used yet');
  // The first passkey came with backup codes, shown once.
  expect(backupCodes).toHaveLength(10);
  await expect(page.getByTestId('passkey-backup-codes')).toContainText('Backup codes left: 10');
  const { credentials } = await cdp.send('WebAuthn.getCredentials', { authenticatorId: id });
  expect(credentials).toHaveLength(1);
  expect(credentials[0].isResidentCredential).toBe(true);
});

test('the passkey is offered first as the second factor', async ({ page, request }) => {
  const { email } = await userWithPasskey(page, request);
  await signOut(page);
  await passwordStep(page, email);
  await expect(page.getByTestId('mfa-use-passkey')).toBeVisible();
  await page.getByTestId('mfa-use-passkey').click();
  await signedIn(page);
});

test('a roaming security key without discoverable credentials works as the second factor', async ({
  page,
  request,
}) => {
  // A USB key that stores no resident credential: the server names it in
  // allowCredentials, so it signs in after the password, but it cannot
  // answer a passwordless request (nothing on the key to discover).
  const email = await newUser(request);
  const { cdp, id } = await virtualAuthenticator(page, { transport: 'usb', hasResidentKey: false });
  await passwordStep(page, email);
  await signedIn(page);
  await addPasskey(page, 'USB key');
  const { credentials } = await cdp.send('WebAuthn.getCredentials', { authenticatorId: id });
  expect(credentials).toHaveLength(1);
  expect(credentials[0].isResidentCredential).toBe(false);
  await signOut(page);
  await passwordStep(page, email);
  await page.getByTestId('mfa-use-passkey').click();
  await signedIn(page);
  // The use moved the key's signature counter and its "Last used" date.
  const after = await cdp.send('WebAuthn.getCredentials', { authenticatorId: id });
  expect(after.credentials[0].signCount).toBeGreaterThan(credentials[0].signCount);
  await openSecurityTab(page);
  await expect(page.getByTestId('passkey-row').filter({ hasText: 'USB key' })).not.toContainText('Not used yet');
});

test('passwordless sign-in after opting in', async ({ page, request }) => {
  await userWithPasskey(page, request);
  await page.getByRole('switch', { name: 'Sign in with a passkey only (passwordless)' }).click();
  await expect(page.getByText('Passwordless sign-in is on.')).toBeVisible();
  await signOut(page);
  // The email field asks for passkey autofill (conditional mediation).  The
  // virtual authenticator answers that request on its own, as a user picking
  // the passkey from the suggestions would: no password, no button.
  await page.goto('/login');
  await signedIn(page);
});

test('passwordless is refused until the user opts in', async ({ page, request }) => {
  await userWithPasskey(page, request);
  await signOut(page);
  await page.goto('/login');
  await expect(page.locator('#userid')).toHaveAttribute('autocomplete', 'username webauthn');
  // The autofill answer is refused ...
  await expect(page.getByTestId('passkey-signin-error')).toContainText('not turned on');
  // ... and so is the "Sign in with a passkey" button.
  await page.getByTestId('passkey-signin').click();
  await expect(page.getByTestId('passkey-signin-error')).toContainText('not turned on');
  await expect(page).toHaveURL(/\/login/);
  await expect(page.locator('#password')).toHaveCount(0);
});

test('removing the passkey needs the password and drops the passkey step', async ({ page, request }) => {
  const { email } = await userWithPasskey(page, request);
  const row = page.getByTestId('passkey-row').filter({ hasText: 'Virtual key' });
  await row.getByRole('button', { name: 'Remove' }).click();
  await page.locator('#passkey-proof-password').fill('not-the-password');
  await page.getByTestId('passkey-remove-confirm').click();
  await expect(page.getByTestId('passkeys-error')).toBeVisible();
  await row.getByRole('button', { name: 'Remove' }).click();
  await page.locator('#passkey-proof-password').fill(PASSWORD);
  await page.getByTestId('passkey-remove-confirm').click();
  await expect(page.getByText('Passkey removed.')).toBeVisible();
  await expect(page.getByTestId('passkey-row')).toHaveCount(0);
  await signOut(page);
  await passwordStep(page, email);
  await signedIn(page);
});

test('the phishing-resistant policy keeps the last passkey and narrows the second step', async ({ page, request }) => {
  const { email } = await userWithPasskey(page, request);
  await setPolicy(request, { phishing_resistant_scope: 'everyone', phishing_resistant_grace_days: 14 });
  try {
    await openSecurityTab(page);
    await page.getByTestId('passkey-row').getByRole('button', { name: 'Remove' }).click();
    await page.locator('#passkey-proof-password').fill(PASSWORD);
    await page.getByTestId('passkey-remove-confirm').click();
    await expect(page.getByTestId('passkeys-error')).toBeVisible();
    await expect(page.getByTestId('passkey-row')).toHaveCount(1);

    await signOut(page);
    await passwordStep(page, email);
    await expect(page.getByTestId('mfa-use-passkey')).toBeVisible();
    // No authenticator app and no emailed code under the policy: the only
    // fallback is a backup code.
    await expect(page.locator('#mfa-code')).toBeVisible();
    await expect(page.getByTestId('mfa-email-code')).toHaveCount(0);
    await expect(page.getByText('If you cannot use your passkey, enter one of your backup codes.')).toBeVisible();
    await page.getByTestId('mfa-use-passkey').click();
    await signedIn(page);
  } finally {
    await setPolicy(request, { phishing_resistant_scope: 'off' });
  }
});

test('under the policy a backup code still signs in, and its use is audited', async ({ page, request }) => {
  const { email, backupCodes } = await userWithPasskey(page, request);
  expect(backupCodes.length).toBeGreaterThan(0);
  await setPolicy(request, { phishing_resistant_scope: 'everyone', phishing_resistant_grace_days: 14 });
  try {
    await signOut(page);
    await passwordStep(page, email);
    await page.locator('#mfa-code').fill(backupCodes[0]);
    await page.getByRole('button', { name: 'Verify' }).click();
    await signedIn(page);
    await openSecurityTab(page);
    await expect(page.getByTestId('passkey-backup-codes')).toContainText(`Backup codes left: ${backupCodes.length - 1}`);

    const token = await adminToken(request);
    const audit = await request.get(`${API}/api/v1/audit-log/list`, {
      headers: { Authorization: `Bearer ${token}` },
      params: { search: 'Backup code used under the phishing-resistant requirement' },
    });
    expect(audit.ok(), `audit list: ${audit.status()} ${await audit.text()}`).toBeTruthy();
    const entries = (await audit.json()).entries as Array<{ username: string; details: Record<string, unknown> }>;
    const mine = entries.find((entry) => entry.username === email);
    expect(mine, 'audit entry for the backup-code use').toBeTruthy();
    expect(mine?.details).toMatchObject({ action: 'sign-in', backup_codes_left: backupCodes.length - 1 });
  } finally {
    await setPolicy(request, { phishing_resistant_scope: 'off' });
  }
});

test('a cloned passkey (counter gone backwards) is refused and disabled', async ({ page, request }) => {
  const { email, cdp, id } = await userWithPasskey(page, request);
  await signOut(page);
  await passwordStep(page, email);
  await page.getByTestId('mfa-use-passkey').click();
  await signedIn(page);

  // The "copy": the same key with its counter wound back to zero.
  const { credentials } = await cdp.send('WebAuthn.getCredentials', { authenticatorId: id });
  const original = credentials[0];
  expect(original.signCount).toBeGreaterThan(0);
  await cdp.send('WebAuthn.removeCredential', { authenticatorId: id, credentialId: original.credentialId });
  await cdp.send('WebAuthn.addCredential', { authenticatorId: id, credential: { ...original, signCount: 0 } });

  // The copy answers the email field's passkey autofill: refused, and the
  // passkey is disabled on the spot.
  await signOut(page);
  await page.goto('/login');
  await expect(page.getByTestId('passkey-signin-error')).toContainText(/disabled/i);
  await expect(page).toHaveURL(/\/login/);

  // The password alone still does not sign in: the passkey is no longer
  // offered, and the second step falls back to a backup or emailed code.
  await page.fill('#userid', email);
  await page.click('button[type="submit"]');
  await page.locator('#password').waitFor({ state: 'visible', timeout: 20000 });
  await page.fill('#password', PASSWORD);
  await page.click('button[type="submit"]');
  await expect(page.locator('#mfa-code')).toBeVisible();
  await expect(page.getByTestId('mfa-use-passkey')).toHaveCount(0);

  // Disabled for good: even the real key (its counter intact) is refused.
  await cdp.send('WebAuthn.removeCredential', { authenticatorId: id, credentialId: original.credentialId });
  await cdp.send('WebAuthn.addCredential', { authenticatorId: id, credential: original });
  await signOut(page);
  await page.goto('/login');
  await expect(page.getByTestId('passkey-signin-error')).toBeVisible();
  await expect(page).toHaveURL(/\/login/);
});

test('an answer signed for another origin is refused', async ({ page, request }) => {
  const { email } = await userWithPasskey(page, request);
  await signOut(page);
  await page.route(/\/api\/auth\/(mfa\/passkey|passkey\/login)\/verify$/, async (route) => {
    const body = route.request().postDataJSON();
    const clientData = JSON.parse(Buffer.from(body.credential.response.clientDataJSON, 'base64url').toString());
    clientData.origin = 'https://sysmanage.example.net';
    body.credential.response.clientDataJSON = Buffer.from(JSON.stringify(clientData)).toString('base64url');
    await route.continue({ postData: JSON.stringify(body) });
  });
  await passwordStep(page, email);
  await page.getByTestId('mfa-use-passkey').click();
  await expect(page.getByTestId('mfa-passkey-error')).toContainText('could not be verified');
  await expect(page).toHaveURL(/\/login/);
});
