// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The default i18next instance (the one src/i18n/i18n.ts initializes), not
// that module itself: importing it would pull initReactI18next into every
// test that mocks react-i18next.
import i18n from 'i18next';

/**
 * The locale to format dates and numbers in: the language the user chose in
 * SysManage, not the browser's.  ``toLocaleString()`` with no argument used
 * the browser's language, so a user who picked German on an English browser
 * saw English dates and "1,234" counts.  i18n codes are "zh_CN"; Intl wants
 * "zh-CN".  ``undefined`` (the browser default) before i18n has a language.
 */
export const appLocale = (): string | undefined => {
    const language = i18n.language || i18n.resolvedLanguage;
    if (!language || language === 'cimode') return undefined;
    return language.replace('_', '-');
};

/**
 * Headers that tell the server which language to answer in: the language the
 * user picked in SysManage, so API messages and errors come back in it (and
 * the server remembers it for the emails it sends this user).  Without this
 * the browser sends its own language, which is wrong for a user who chose
 * German on an English browser.  Empty before i18n has a language, which
 * leaves the browser's default in place.  Every hand-written ``fetch`` to
 * /api must spread this in; the shared axios client adds it on its own.
 */
export const languageHeaders = (): Record<string, string> => {
    const locale = appLocale();
    return locale ? { 'Accept-Language': locale } : {};
};
