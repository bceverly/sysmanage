// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Multi-Factor Authentication API client (Phase 10.3).
 *
 * Wraps the ``/api/auth/mfa/*`` and ``/api/settings/mfa`` endpoints so
 * the profile page (enrollment) and login page (challenge) don't have
 * to talk to axios directly.
 */

import type { AxiosRequestConfig } from 'axios';

import axiosInstance from './api';
import { isBearerToken, storeBearerToken } from './bearerToken';

/**
 * Enrolling, replacing or disabling the second factor ends every other
 * session of the account; this one continues on the token the server
 * returns with the answer.
 */
const keepSession = (data: { Authorization?: string } | undefined): void => {
  if (isBearerToken(data?.Authorization)) {
    storeBearerToken(data.Authorization);
  }
};

/**
 * Config for a request that carries the account password.  A wrong password
 * is a 401, and the response interceptor answers any 401 by refreshing the
 * session and sending the request again -- with the same wrong password,
 * which the server would count twice toward the account lockout.  Marking the
 * request as already retried makes the 401 reach the caller as it is.
 */
const PASSWORD_REQUEST = { _retry: true } as AxiosRequestConfig;

export interface MfaStatus {
  enrolled: boolean;
  enrolled_at?: string | null;
  last_used_at?: string | null;
  last_used_method?: string | null;
  remaining_backup_codes: number;
  admin_required: boolean;
  grace_period_days: number;
}

export interface EnrollStartResponse {
  secret: string;
  provisioning_uri: string;
  issuer: string;
  account_name: string;
}

export interface EnrollCompleteResponse {
  backup_codes: string[];
  enrolled_at: string;
  Authorization?: string;
}

export interface MfaSettings {
  issuer_name: string;
  totp_digits: number;
  totp_period_seconds: number;
  backup_code_count: number;
  admin_required: boolean;
  grace_period_days: number;
  updated_at?: string | null;
}

export const getMfaStatus = async (): Promise<MfaStatus> => {
  const response = await axiosInstance.get<MfaStatus>('/api/auth/mfa/status');
  return response.data;
};

/**
 * Start enrolling.  ``password`` is required (and only used) when this
 * replaces an enrollment that is already confirmed; the old authenticator
 * keeps working until ``enrollComplete`` confirms the new one.
 */
export const enrollStart = async (password?: string): Promise<EnrollStartResponse> => {
  const url = '/api/auth/mfa/enroll/start';
  const response = password
    ? await axiosInstance.post<EnrollStartResponse>(url, { password }, PASSWORD_REQUEST)
    : await axiosInstance.post<EnrollStartResponse>(url, {});
  return response.data;
};

/** Confirm with a first code; ``password`` again when replacing an enrollment. */
export const enrollComplete = async (
  code: string,
  password?: string,
): Promise<EnrollCompleteResponse> => {
  const url = '/api/auth/mfa/enroll/complete';
  const response = password
    ? await axiosInstance.post<EnrollCompleteResponse>(url, { code, password }, PASSWORD_REQUEST)
    : await axiosInstance.post<EnrollCompleteResponse>(url, { code });
  keepSession(response.data);
  return response.data;
};

export interface MfaEmailCodeResponse {
  sent: boolean;
  message: string;
}

/**
 * Ask the server to email a one-time code for the login second factor.
 * ``pendingToken`` is the one the password step returned; the code goes to
 * the account's own address and is entered like an authenticator code.  A
 * 401 means the pending token died -- there is no session to refresh, so
 * the request is marked as already retried and the 401 reaches the caller.
 * ``language`` is the page's language, so the email reads like the page.
 */
export const requestMfaEmailCode = async (
  pendingToken: string,
  language?: string,
): Promise<MfaEmailCodeResponse> => {
  const response = await axiosInstance.post<MfaEmailCodeResponse>(
    '/api/auth/mfa/email/request',
    language ? { pending_token: pendingToken, language } : { pending_token: pendingToken },
    PASSWORD_REQUEST,
  );
  return response.data;
};

export const disableMfa = async (
  password: string,
): Promise<{ message: string; enrolled: boolean }> => {
  const response = await axiosInstance.post<{
    message: string;
    enrolled: boolean;
    Authorization?: string;
  }>('/api/auth/mfa/disable', { password }, PASSWORD_REQUEST);
  keepSession(response.data);
  return response.data;
};

export const regenerateBackupCodes = async (
  code: string,
): Promise<EnrollCompleteResponse> => {
  const response = await axiosInstance.post<EnrollCompleteResponse>(
    '/api/auth/mfa/backup-codes/regenerate',
    { code },
  );
  return response.data;
};

export const getMfaSettings = async (): Promise<MfaSettings> => {
  const response = await axiosInstance.get<MfaSettings>('/api/settings/mfa');
  return response.data;
};

export const updateMfaSettings = async (
  patch: Partial<MfaSettings>,
): Promise<MfaSettings> => {
  const response = await axiosInstance.put<MfaSettings>('/api/settings/mfa', patch);
  return response.data;
};
