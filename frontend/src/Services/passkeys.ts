// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Passkeys (WebAuthn / FIDO2): the browser side and the API client.
 *
 * The server sends WebAuthn options as JSON (binary fields base64url) and
 * checks the browser's answer itself: the relying party ID and origin come
 * from the server's configuration, never from here.  This module only turns
 * JSON into what ``navigator.credentials`` wants and back.
 */

import type { AxiosRequestConfig } from 'axios';

import axiosInstance from './api';
import { isBearerToken, storeBearerToken } from './bearerToken';

// A request that carries the password: a 401 must reach the caller as it is
// (see Services/mfa.ts PASSWORD_REQUEST).
const PASSWORD_REQUEST = { _retry: true } as AxiosRequestConfig;

const keepSession = (data: { Authorization?: string } | undefined): void => {
  if (isBearerToken(data?.Authorization)) {
    storeBearerToken(data.Authorization);
  }
};

// ---------------------------------------------------------------------------
// base64url <-> bytes
// ---------------------------------------------------------------------------

export const toBase64Url = (buffer: ArrayBuffer | ArrayBufferView): string => {
  const bytes = buffer instanceof ArrayBuffer
    ? new Uint8Array(buffer)
    : new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
  let text = '';
  bytes.forEach((b) => { text += String.fromCodePoint(b); });
  const encoded = globalThis.btoa(text).replaceAll('+', '-').replaceAll('/', '_');
  // Drop the '=' padding by index, not with a /=+$/ regex (backtracking).
  let end = encoded.length;
  while (end > 0 && encoded[end - 1] === '=') end -= 1;
  return encoded.slice(0, end);
};

export const fromBase64Url = (value: string): ArrayBuffer => {
  const padded = value.replaceAll('-', '+').replaceAll('_', '/') + '='.repeat((4 - (value.length % 4)) % 4);
  const text = globalThis.atob(padded);
  const bytes = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i += 1) {
    bytes[i] = text.codePointAt(i) ?? 0;
  }
  return bytes.buffer;
};

// ---------------------------------------------------------------------------
// Options (server JSON -> browser) and answers (browser -> server JSON)
// ---------------------------------------------------------------------------

interface DescriptorJSON {
  id: string;
  type: string;
  transports?: string[];
}

export interface CreationOptionsJSON {
  challenge: string;
  rp: { id: string; name: string };
  user: { id: string; name: string; displayName: string };
  pubKeyCredParams: { type: string; alg: number }[];
  timeout?: number;
  excludeCredentials?: DescriptorJSON[];
  authenticatorSelection?: Record<string, unknown>;
  attestation?: string;
  extensions?: Record<string, unknown>;
}

export interface RequestOptionsJSON {
  challenge: string;
  rpId?: string;
  timeout?: number;
  allowCredentials?: DescriptorJSON[];
  userVerification?: string;
}

const descriptor = (d: DescriptorJSON): PublicKeyCredentialDescriptor => ({
  id: fromBase64Url(d.id),
  type: 'public-key',
  ...(d.transports ? { transports: d.transports as AuthenticatorTransport[] } : {}),
});

export const toCreationOptions = (json: CreationOptionsJSON): PublicKeyCredentialCreationOptions => ({
  challenge: fromBase64Url(json.challenge),
  rp: json.rp,
  user: { id: fromBase64Url(json.user.id), name: json.user.name, displayName: json.user.displayName },
  pubKeyCredParams: json.pubKeyCredParams as PublicKeyCredentialParameters[],
  timeout: json.timeout,
  excludeCredentials: (json.excludeCredentials ?? []).map(descriptor),
  authenticatorSelection: json.authenticatorSelection as AuthenticatorSelectionCriteria,
  attestation: json.attestation as AttestationConveyancePreference,
  extensions: json.extensions as AuthenticationExtensionsClientInputs,
});

export const toRequestOptions = (json: RequestOptionsJSON): PublicKeyCredentialRequestOptions => ({
  challenge: fromBase64Url(json.challenge),
  rpId: json.rpId,
  timeout: json.timeout,
  allowCredentials: (json.allowCredentials ?? []).map(descriptor),
  userVerification: json.userVerification as UserVerificationRequirement,
});

type AnyCredential = PublicKeyCredential & {
  response: AuthenticatorResponse & {
    attestationObject?: ArrayBuffer;
    authenticatorData?: ArrayBuffer;
    signature?: ArrayBuffer;
    userHandle?: ArrayBuffer | null;
    getTransports?: () => string[];
  };
};

/** The JSON form of a ``create`` or ``get`` answer the server reads. */
export const credentialToJSON = (credential: Credential): Record<string, unknown> => {
  const cred = credential as AnyCredential;
  const r = cred.response;
  const response: Record<string, unknown> = { clientDataJSON: toBase64Url(r.clientDataJSON) };
  if (r.attestationObject) {
    response.attestationObject = toBase64Url(r.attestationObject);
    response.transports = typeof r.getTransports === 'function' ? r.getTransports() : [];
  }
  if (r.authenticatorData) response.authenticatorData = toBase64Url(r.authenticatorData);
  if (r.signature) response.signature = toBase64Url(r.signature);
  if (r.userHandle) response.userHandle = toBase64Url(r.userHandle);
  return {
    id: cred.id,
    rawId: toBase64Url(cred.rawId),
    type: cred.type,
    response,
    authenticatorAttachment: cred.authenticatorAttachment ?? undefined,
    clientExtensionResults: typeof cred.getClientExtensionResults === 'function'
      ? cred.getClientExtensionResults()
      : {},
  };
};

// ---------------------------------------------------------------------------
// What this browser and page can do
// ---------------------------------------------------------------------------

export type BrowserProblem = 'insecure' | 'unsupported' | null;

/**
 * Why this page cannot use passkeys, or null.  Browsers allow WebAuthn only
 * in a secure context: HTTPS with a certificate they trust, or localhost.
 */
export const browserProblem = (): BrowserProblem => {
  if (!globalThis.isSecureContext) return 'insecure';
  if (globalThis.PublicKeyCredential === undefined || !globalThis.navigator?.credentials) {
    return 'unsupported';
  }
  return null;
};

/** Whether the browser can offer passkeys in the email field's autofill. */
export const conditionalUiAvailable = async (): Promise<boolean> => {
  if (browserProblem() !== null) return false;
  const pkc = globalThis.PublicKeyCredential as unknown as {
    isConditionalMediationAvailable?: () => Promise<boolean>;
  };
  if (typeof pkc.isConditionalMediationAvailable !== 'function') return false;
  try {
    return await pkc.isConditionalMediationAvailable();
  } catch {
    return false;
  }
};

/** True when the user (or the browser) cancelled or the prompt timed out. */
export const isCancelled = (err: unknown): boolean => {
  const name = (err as { name?: string } | null)?.name;
  return name === 'NotAllowedError' || name === 'AbortError';
};

// ---------------------------------------------------------------------------
// API
// ---------------------------------------------------------------------------

export interface Passkey {
  id: string;
  name: string;
  created_at: string | null;
  last_used_at: string | null;
  transports: string[];
  aaguid: string | null;
  attestation_format: string | null;
  backup_eligible: boolean;
  backed_up: boolean;
  discoverable: boolean | null;
  disabled_at: string | null;
  disabled_reason: string | null;
}

export interface PasskeyEnvironment {
  available: boolean;
  problem: string | null;
  rp_id: string;
  origin: string;
}

export interface PasskeySummary {
  passkeys: Passkey[];
  environment: PasskeyEnvironment;
  passwordless: { policy: 'allowed' | 'required' | 'forbidden'; preference: boolean; enabled: boolean };
  phishing_resistant: { in_scope: boolean; deadline: string | null; satisfied: boolean };
  authenticator_enrolled: boolean;
  /** Unused backup codes (the authenticator app's set, or the passkey set). */
  backup_codes_left: number;
  has_password: boolean;
}

/** The account password, or a code from the authenticator app / a backup code. */
export interface Proof {
  password?: string;
  code?: string;
}

interface Ceremony<T> {
  challenge_id: string;
  options: T;
}

export const getPasskeys = async (): Promise<PasskeySummary> =>
  (await axiosInstance.get<PasskeySummary>('/api/auth/passkeys')).data;

export const getPasskeyEnvironment = async (): Promise<PasskeyEnvironment> =>
  (await axiosInstance.get<PasskeyEnvironment>('/api/auth/passkeys/environment', PASSWORD_REQUEST)).data;

/**
 * Register a passkey: the server checks ``proof``, the browser creates the
 * credential (the user touches the key or unlocks the device), the server
 * verifies and stores it.
 */
export interface RegisterResult {
  passkey: Passkey;
  /** Issued with the account's first passkey: shown once, never again. */
  backupCodes: string[] | null;
}

export const registerPasskey = async (name: string, proof: Proof): Promise<RegisterResult> => {
  const start = await axiosInstance.post<Ceremony<CreationOptionsJSON>>(
    '/api/auth/passkeys/register/options',
    proof,
    PASSWORD_REQUEST,
  );
  const credential = await globalThis.navigator.credentials.create({
    publicKey: toCreationOptions(start.data.options),
  });
  if (!credential) throw new Error('no credential');
  const done = await axiosInstance.post<{ passkey: Passkey; backup_codes?: string[]; Authorization?: string }>(
    '/api/auth/passkeys/register/verify',
    { challenge_id: start.data.challenge_id, credential: credentialToJSON(credential), name },
  );
  keepSession(done.data);
  return { passkey: done.data.passkey, backupCodes: done.data.backup_codes ?? null };
};

/** A new set of backup codes for a passkey user without an authenticator app. */
export const regeneratePasskeyBackupCodes = async (proof: Proof): Promise<string[]> =>
  (
    await axiosInstance.post<{ backup_codes: string[] }>(
      '/api/auth/passkeys/backup-codes/regenerate',
      proof,
      PASSWORD_REQUEST,
    )
  ).data.backup_codes;

export const renamePasskey = async (id: string, name: string): Promise<Passkey> =>
  (await axiosInstance.put<{ passkey: Passkey }>(`/api/auth/passkeys/${encodeURIComponent(id)}`, { name })).data.passkey;

export const removePasskey = async (id: string, proof: Proof): Promise<void> => {
  const response = await axiosInstance.post<{ Authorization?: string }>(
    `/api/auth/passkeys/${encodeURIComponent(id)}/remove`,
    proof,
    PASSWORD_REQUEST,
  );
  keepSession(response.data);
};

export const setPasswordless = async (enabled: boolean): Promise<PasskeySummary> =>
  (await axiosInstance.put<PasskeySummary>('/api/auth/passkey-preferences', { passwordless_enabled: enabled })).data;

export interface SignInResult {
  Authorization: string;
  userid?: string;
  method: string;
}

/** The second factor after the password: ``pendingToken`` from /login. */
export const signInWithPasskeySecondFactor = async (pendingToken: string): Promise<SignInResult> => {
  const start = await axiosInstance.post<Ceremony<RequestOptionsJSON>>(
    '/api/auth/mfa/passkey/options',
    { pending_token: pendingToken },
    PASSWORD_REQUEST,
  );
  const credential = await globalThis.navigator.credentials.get({ publicKey: toRequestOptions(start.data.options) });
  if (!credential) throw new Error('no credential');
  return (await axiosInstance.post<SignInResult>(
    '/api/auth/mfa/passkey/verify',
    { pending_token: pendingToken, challenge_id: start.data.challenge_id, credential: credentialToJSON(credential) },
    PASSWORD_REQUEST,
  )).data;
};

/**
 * Passwordless sign-in.  ``conditional`` asks the browser to offer the
 * passkeys in the email field's autofill (and wait until one is picked);
 * otherwise the browser shows its own passkey dialog.  ``signal`` cancels a
 * waiting conditional request (only one request may be pending at a time).
 */
export const signInWithPasskey = async (
  conditional: boolean,
  signal?: AbortSignal,
): Promise<SignInResult> => {
  const start = await axiosInstance.post<Ceremony<RequestOptionsJSON>>(
    '/api/auth/passkey/login/options',
    {},
    PASSWORD_REQUEST,
  );
  const request: CredentialRequestOptions = { publicKey: toRequestOptions(start.data.options) };
  if (conditional) (request as { mediation?: string }).mediation = 'conditional';
  if (signal) request.signal = signal;
  const credential = await globalThis.navigator.credentials.get(request);
  if (!credential) throw new Error('no credential');
  return (await axiosInstance.post<SignInResult>(
    '/api/auth/passkey/login/verify',
    { challenge_id: start.data.challenge_id, credential: credentialToJSON(credential) },
    PASSWORD_REQUEST,
  )).data;
};

// ---------------------------------------------------------------------------
// Administration
// ---------------------------------------------------------------------------

export interface PasskeySettings {
  phishing_resistant_scope: 'off' | 'admins' | 'everyone';
  phishing_resistant_grace_days: number;
  phishing_resistant_since: string | null;
  passwordless_policy: 'allowed' | 'required' | 'forbidden';
  tenant_id: string | null;
  tenant_passwordless_policy: 'allowed' | 'required' | 'forbidden' | 'inherit' | null;
  environment: PasskeyEnvironment;
}

export interface SignInFactorRow {
  user_id: string;
  userid: string;
  is_admin: boolean;
  active: boolean;
  single_sign_on: boolean;
  password: boolean;
  authenticator_app: boolean;
  backup_codes_left: number;
  passkeys: number;
  passwordless: boolean;
  phishing_resistant_required: boolean;
  phishing_resistant_deadline: string | null;
  phishing_resistant_ok: boolean;
}

export const getPasskeySettings = async (): Promise<PasskeySettings> =>
  (await axiosInstance.get<PasskeySettings>('/api/settings/passkeys')).data;

export const updatePasskeySettings = async (patch: Partial<PasskeySettings>): Promise<PasskeySettings> =>
  (await axiosInstance.put<PasskeySettings>('/api/settings/passkeys', patch)).data;

export const getSignInFactors = async (): Promise<SignInFactorRow[]> =>
  (await axiosInstance.get<{ users: SignInFactorRow[] }>('/api/settings/sign-in-factors')).data.users;

export const resetSignInFactors = async (userId: string): Promise<void> => {
  await axiosInstance.post(`/api/settings/sign-in-factors/${encodeURIComponent(userId)}/reset`, {});
};
