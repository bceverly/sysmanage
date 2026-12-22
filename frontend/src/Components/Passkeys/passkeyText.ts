// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Messages shared by the passkey screens: why passkeys cannot work here,
 * and what went wrong with a passkey prompt.  Every key is a literal t()
 * call so the i18n tooling sees it.
 */

import type { TFunction } from 'i18next';

import { browserProblem, isCancelled } from '../../Services/passkeys';

/** Why this page (the browser) cannot use passkeys, or null. */
export const browserProblemText = (t: TFunction): string | null => {
  const problem = browserProblem();
  if (problem === 'insecure') {
    return t(
      'passkeys.problem.insecure',
      'This page is not a secure context, so your browser will not use passkeys here. Open the console over HTTPS with a certificate your browser trusts (or on localhost).',
    );
  }
  if (problem === 'unsupported') {
    return t('passkeys.problem.unsupported', 'This browser does not support passkeys.');
  }
  return null;
};

/** Why the server's configured address cannot use passkeys, or null. */
export const serverProblemText = (t: TFunction, problem: string | null | undefined): string | null => {
  switch (problem) {
    case null:
    case undefined:
      return null;
    case 'not_https':
      return t(
        'passkeys.problem.notHttps',
        "The console's public address uses plain HTTP. Passkeys need HTTPS with a certificate browsers trust; an administrator sets the address (webui.public_url).",
      );
    case 'ip_address':
      return t(
        'passkeys.problem.ipAddress',
        "The console's public address is an IP address. Passkeys need a host name; an administrator sets the address (webui.public_url).",
      );
    case 'library_missing':
      return t(
        'passkeys.problem.libraryMissing',
        'This server was installed without passkey support (the py_webauthn library is missing).',
      );
    default:
      return t(
        'passkeys.problem.noHost',
        "The console's public address has no host name. An administrator sets it (webui.public_url).",
      );
  }
};

/** What to say when a passkey prompt or request failed. */
export const passkeyErrorText = (t: TFunction, err: unknown): string => {
  if (isCancelled(err)) {
    return t('passkeys.error.cancelled', 'The passkey prompt was cancelled or timed out.');
  }
  if ((err as { name?: string } | null)?.name === 'InvalidStateError') {
    return t('passkeys.error.alreadyRegistered', 'This passkey is already registered to your account.');
  }
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
  if (typeof detail === 'string' && detail) return detail;
  return t('passkeys.error.generic', 'The passkey could not be used. Try again.');
};
