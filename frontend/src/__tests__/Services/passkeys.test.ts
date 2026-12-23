// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { vi, beforeEach, afterEach, describe, test, expect } from 'vitest';

vi.mock('../../Services/api', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn() },
}));
vi.mock('../../Services/bearerToken', () => ({
  isBearerToken: (v: unknown) => typeof v === 'string' && v.length > 0,
  storeBearerToken: vi.fn(),
}));

import api from '../../Services/api';
import { storeBearerToken } from '../../Services/bearerToken';
import {
  browserProblem,
  conditionalUiAvailable,
  credentialToJSON,
  fromBase64Url,
  isCancelled,
  registerPasskey,
  removePasskey,
  signInWithPasskey,
  signInWithPasskeySecondFactor,
  toBase64Url,
  toCreationOptions,
  toRequestOptions,
} from '../../Services/passkeys';

const m = (fn: unknown) => fn as ReturnType<typeof vi.fn>;
const bytes = (...values: number[]) => new Uint8Array(values).buffer;

const fakeAssertion = () => ({
  id: 'AQID',
  rawId: bytes(1, 2, 3),
  type: 'public-key',
  authenticatorAttachment: 'platform',
  getClientExtensionResults: () => ({}),
  response: {
    clientDataJSON: bytes(4),
    authenticatorData: bytes(5),
    signature: bytes(6),
    userHandle: bytes(7),
  },
});

const setBrowser = (secure: boolean, credentials?: { create?: unknown; get?: unknown }) => {
  vi.stubGlobal('isSecureContext', secure);
  vi.stubGlobal('PublicKeyCredential', credentials ? class {} : undefined);
  Object.defineProperty(globalThis.navigator, 'credentials', {
    value: credentials,
    configurable: true,
  });
};

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('base64url', () => {
  test('round-trips bytes without padding or + and /', () => {
    const raw = new Uint8Array([251, 255, 191, 0, 1]);
    const text = toBase64Url(raw);
    expect(text).not.toMatch(/[+/=]/);
    expect(new Uint8Array(fromBase64Url(text))).toEqual(raw);
  });

  test('accepts a typed-array view, not just its whole buffer', () => {
    const backing = new Uint8Array([9, 1, 2, 9]);
    expect(toBase64Url(backing.subarray(1, 3))).toBe(toBase64Url(new Uint8Array([1, 2])));
  });

  test('strips exactly the padding: none, one or two = signs', () => {
    expect(toBase64Url(new Uint8Array([]))).toBe('');
    expect(toBase64Url(new Uint8Array([251]))).toBe('-w');
    expect(toBase64Url(new Uint8Array([251, 255]))).toBe('-_8');
    expect(toBase64Url(new Uint8Array([1, 2, 3]))).toBe('AQID');
    expect(toBase64Url(new Uint8Array([1, 2, 3, 4]))).toBe('AQIDBA');
  });

  test('a long input is encoded whole and round-trips', () => {
    const raw = new Uint8Array(100_000).map((_, i) => i % 256);
    const text = toBase64Url(raw);
    expect(text).toHaveLength(Math.ceil((raw.length * 4) / 3));
    expect(new Uint8Array(fromBase64Url(text))).toEqual(raw);
  });
});

describe('options and answers', () => {
  test('creation options decode the challenge, user id and excluded credentials', () => {
    const options = toCreationOptions({
      challenge: 'AQID',
      rp: { id: 'console.example.test', name: 'SysManage' },
      user: { id: 'BAU', name: 'a@example.com', displayName: 'a@example.com' },
      pubKeyCredParams: [{ type: 'public-key', alg: -7 }],
      excludeCredentials: [{ id: 'Bg', type: 'public-key', transports: ['usb'] }],
      authenticatorSelection: { userVerification: 'required' },
    });
    expect(new Uint8Array(options.challenge as ArrayBuffer)).toEqual(new Uint8Array([1, 2, 3]));
    expect(new Uint8Array(options.user.id as ArrayBuffer)).toEqual(new Uint8Array([4, 5]));
    expect(options.excludeCredentials?.[0].transports).toEqual(['usb']);
  });

  test('request options keep the server RP ID and user verification', () => {
    const options = toRequestOptions({ challenge: 'AQID', rpId: 'console.example.test', userVerification: 'required' });
    expect(options.rpId).toBe('console.example.test');
    expect(options.userVerification).toBe('required');
    expect(options.allowCredentials).toEqual([]);
  });

  test('an assertion is encoded field by field', () => {
    const json = credentialToJSON(fakeAssertion() as unknown as Credential);
    expect(json).toMatchObject({
      id: 'AQID',
      rawId: 'AQID',
      response: { clientDataJSON: 'BA', authenticatorData: 'BQ', signature: 'Bg', userHandle: 'Bw' },
    });
  });

  test('an attestation carries the transports', () => {
    const credential = {
      ...fakeAssertion(),
      response: { clientDataJSON: bytes(1), attestationObject: bytes(2), getTransports: () => ['internal'] },
    };
    const json = credentialToJSON(credential as unknown as Credential) as { response: Record<string, unknown> };
    expect(json.response.attestationObject).toBe('Ag');
    expect(json.response.transports).toEqual(['internal']);
  });
});

describe('what the browser can do', () => {
  test('an insecure page is reported before anything else', () => {
    setBrowser(false, { get: vi.fn() });
    expect(browserProblem()).toBe('insecure');
  });

  test('a secure page without WebAuthn is unsupported', () => {
    setBrowser(true, undefined);
    expect(browserProblem()).toBe('unsupported');
  });

  test('conditional UI follows the browser', async () => {
    setBrowser(true, { get: vi.fn() });
    expect(await conditionalUiAvailable()).toBe(false);
    vi.stubGlobal('PublicKeyCredential', { isConditionalMediationAvailable: () => Promise.resolve(true) });
    expect(await conditionalUiAvailable()).toBe(true);
  });

  test('cancelled prompts are recognized', () => {
    expect(isCancelled({ name: 'NotAllowedError' })).toBe(true);
    expect(isCancelled({ name: 'AbortError' })).toBe(true);
    expect(isCancelled(new Error('x'))).toBe(false);
  });
});

describe('ceremonies', () => {
  test('registration sends the proof, then the credential and name, and keeps the new token', async () => {
    const create = vi.fn().mockResolvedValue({
      ...fakeAssertion(),
      response: { clientDataJSON: bytes(1), attestationObject: bytes(2) },
    });
    setBrowser(true, { create });
    m(api.post)
      .mockResolvedValueOnce({
        data: {
          challenge_id: 'c1',
          options: {
            challenge: 'AQID',
            rp: { id: 'h', name: 'S' },
            user: { id: 'AQ', name: 'u', displayName: 'u' },
            pubKeyCredParams: [],
          },
        },
      })
      .mockResolvedValueOnce({ data: { passkey: { id: 'p1' }, Authorization: 'tok' } });
    const result = await registerPasskey('Laptop', { password: 'pw' });
    expect(result).toEqual({ passkey: { id: 'p1' }, backupCodes: null });
    expect(m(api.post).mock.calls[0][1]).toEqual({ password: 'pw' });
    expect(m(api.post).mock.calls[1][1]).toMatchObject({ challenge_id: 'c1', name: 'Laptop' });
    expect(storeBearerToken).toHaveBeenCalledWith('tok');
  });

  test('the second factor sends the pending token both times', async () => {
    setBrowser(true, { get: vi.fn().mockResolvedValue(fakeAssertion()) });
    m(api.post)
      .mockResolvedValueOnce({ data: { challenge_id: 'c2', options: { challenge: 'AQ' } } })
      .mockResolvedValueOnce({ data: { Authorization: 'session', method: 'passkey' } });
    const result = await signInWithPasskeySecondFactor('pend');
    expect(result.Authorization).toBe('session');
    expect(m(api.post).mock.calls[0][1]).toEqual({ pending_token: 'pend' });
    expect(m(api.post).mock.calls[1][1]).toMatchObject({ pending_token: 'pend', challenge_id: 'c2' });
  });

  test('passwordless autofill asks for conditional mediation', async () => {
    const get = vi.fn().mockResolvedValue(fakeAssertion());
    setBrowser(true, { get });
    m(api.post)
      .mockResolvedValueOnce({ data: { challenge_id: 'c3', options: { challenge: 'AQ' } } })
      .mockResolvedValueOnce({ data: { Authorization: 'session', method: 'passkey_passwordless' } });
    const signal = new AbortController().signal;
    await signInWithPasskey(true, signal);
    expect(get.mock.calls[0][0]).toMatchObject({ mediation: 'conditional', signal });
  });

  test('a refused prompt never reaches the verify step', async () => {
    setBrowser(true, { get: vi.fn().mockResolvedValue(null) });
    m(api.post).mockResolvedValueOnce({ data: { challenge_id: 'c4', options: { challenge: 'AQ' } } });
    await expect(signInWithPasskey(false)).rejects.toThrow();
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  test('removal posts the proof and keeps the reissued token', async () => {
    m(api.post).mockResolvedValueOnce({ data: { removed: true, Authorization: 'new' } });
    await removePasskey('p/1', { code: '123456' });
    expect(m(api.post).mock.calls[0][0]).toBe('/api/auth/passkeys/p%2F1/remove');
    expect(storeBearerToken).toHaveBeenCalledWith('new');
  });
});
