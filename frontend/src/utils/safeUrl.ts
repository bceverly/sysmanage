// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * A URL from the API that the console puts in an href (ROADMAP 28.5).
 *
 * Only http(s) is returned: a stored `javascript:` or `data:` URL would run
 * script on the console's origin when clicked.  Anything else is undefined,
 * so the caller shows no link.
 */
export const safeHttpUrl = (value: string | null | undefined): string | undefined => {
  if (!value) return undefined;
  try {
    const url = new URL(value);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : undefined;
  } catch {
    return undefined;
  }
};
