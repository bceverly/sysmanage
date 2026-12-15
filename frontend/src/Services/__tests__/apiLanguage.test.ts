// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Every API call says which language to answer in: the one the user picked in
// SysManage, not the browser's.  The server used to answer every user in its
// own language, because nothing told it otherwise.

import i18n from 'i18next';
import type { InternalAxiosRequestConfig } from 'axios';
import { beforeAll, describe, expect, it } from 'vitest';
import axiosInstance from '../api';
import { languageHeaders } from '../../utils/locale';

type Fulfilled = (_config: InternalAxiosRequestConfig) => InternalAxiosRequestConfig;

const requestInterceptor = (): Fulfilled => {
    const manager = axiosInstance.interceptors.request as unknown as {
        handlers: Array<{ fulfilled: Fulfilled } | null>;
    };
    const handler = manager.handlers.find((h) => h !== null);
    if (!handler) throw new Error('no request interceptor');
    return handler.fulfilled;
};

describe('Accept-Language on API requests', () => {
    beforeAll(async () => {
        if (!i18n.isInitialized) {
            await i18n.init({ lng: 'en', resources: {} });
        }
    });

    it('names the language selected in the UI', async () => {
        await i18n.changeLanguage('de');
        expect(languageHeaders()).toEqual({ 'Accept-Language': 'de' });
    });

    it('sends the region with a hyphen, as HTTP expects', async () => {
        await i18n.changeLanguage('zh_CN');
        expect(languageHeaders()).toEqual({ 'Accept-Language': 'zh-CN' });
    });

    it('is added to every request of the shared client', async () => {
        await i18n.changeLanguage('ja');
        const config = requestInterceptor()({ headers: {} } as InternalAxiosRequestConfig);
        expect(config.headers['Accept-Language']).toBe('ja');
    });

    it('follows a language change without a reload', async () => {
        await i18n.changeLanguage('fr');
        const first = requestInterceptor()({ headers: {} } as InternalAxiosRequestConfig);
        await i18n.changeLanguage('ko');
        const second = requestInterceptor()({ headers: {} } as InternalAxiosRequestConfig);
        expect(first.headers['Accept-Language']).toBe('fr');
        expect(second.headers['Accept-Language']).toBe('ko');
    });
});
