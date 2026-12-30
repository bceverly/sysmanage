// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/** The folders under public/locales: one catalog per language, plus the two
 * Chinese scripts, which are the only region-specific ones. */
export const CATALOGS = [
  'en', 'es', 'fr', 'de', 'it', 'pt', 'nl', 'ja',
  'zh_CN', 'zh_TW', 'ko', 'ru', 'ar', 'hi',
] as const;

const TRADITIONAL = ['zh-tw', 'zh-hk', 'zh-mo', 'zh-hant'];

/** The catalog folder for any language code a browser, localStorage or a
 * caller reports ('en-US', 'zh-Hant-TW', 'zh_CN', 'pt-BR'), or 'en'.
 *
 * i18next's own `load: 'languageOnly'` cut every code to its base language,
 * which turned zh_CN and zh_TW into 'zh': /locales/zh/ does not exist, so
 * Chinese never loaded (2026-12-28).  Mapping here keeps both scripts. */
export const catalogFor = (code: string | undefined | null): string => {
  if (!code) return 'en';
  const lower = code.replaceAll('_', '-').toLowerCase();
  if (lower === 'zh' || lower.startsWith('zh-')) {
    return TRADITIONAL.some((t) => lower === t || lower.startsWith(`${t}-`))
      ? 'zh_TW'
      : 'zh_CN';
  }
  const base = lower.split('-')[0];
  return (CATALOGS as readonly string[]).includes(base) ? base : 'en';
};
