// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Host-identity checks shared by the clone and rebuild dialogs.
 *
 * Written without nested regular-expression quantifiers: the security lint
 * (security/detect-unsafe-regex) refuses those, and these run on every
 * keystroke in a dialog field.
 */

const LABEL_CHARS = /^[a-z0-9-]+$/;
const HEX_PAIR = /^[0-9a-fA-F]{2}$/;

/** A DNS host label: 1-63 of a-z, 0-9 and '-', not starting or ending in '-'. */
export const isHostLabel = (name: string): boolean =>
  name.length >= 1 && name.length <= 63 && LABEL_CHARS.test(name) && !name.startsWith('-') && !name.endsWith('-');

/** A MAC address written as six colon-separated hex pairs (aa:bb:cc:dd:ee:ff). */
export const isMacAddress = (mac: string): boolean => {
  const parts = mac.split(':');
  return parts.length === 6 && parts.every((part) => HEX_PAIR.test(part));
};
