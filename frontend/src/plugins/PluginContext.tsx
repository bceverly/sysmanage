// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * React context that provides plugin state to components.
 *
 * Wraps the PluginManager singleton in a React context so that
 * components re-render when plugins are registered.
 */

// import.meta.env comes from vite/client (tsconfig "types"); this adds the
// variables the frontend reads.
declare global {
    interface ImportMetaEnv {
        readonly VITE_BACKEND_PORT?: string;
    }
}

import React, { createContext, useContext, useState, useEffect, useCallback, useMemo } from 'react';
import { pluginManager } from './PluginManager';
import { languageHeaders } from '../utils/locale';
import type {
    PluginNavItem,
    PluginRoute,
    PluginHostDetailTab,
    PluginSettingsTab,
    PluginNavbarWidget,
    PluginAppBanner,
} from './types';

interface PluginContextValue {
    navItems: PluginNavItem[];
    routes: PluginRoute[];
    hostDetailTabs: PluginHostDetailTab[];
    settingsTabs: PluginSettingsTab[];
    navbarWidgets: PluginNavbarWidget[];
    appBanners: PluginAppBanner[];
    pluginsLoaded: boolean;
}

// Retry plugin discovery while the server restarts: 2 s, 4 s, ... up to
// 30 s apart, for about ten minutes.
const PLUGIN_RETRY_BASE_MS = 2000;
const PLUGIN_RETRY_MAX_MS = 30000;
const PLUGIN_LOAD_MAX_TRIES = 25;

const PluginContext = createContext<PluginContextValue>({
    navItems: [],
    routes: [],
    hostDetailTabs: [],
    settingsTabs: [],
    navbarWidgets: [],
    appBanners: [],
    pluginsLoaded: false,
});

export const usePlugins = (): PluginContextValue => useContext(PluginContext);

interface PluginProviderProps {
    children: React.ReactNode;
}

export const PluginProvider: React.FC<PluginProviderProps> = ({ children }) => {
    const [revision, setRevision] = useState(0);
    const [pluginsLoaded, setPluginsLoaded] = useState(false);

    // Subscribe to plugin manager changes
    useEffect(() => {
        const unsubscribe = pluginManager.subscribe(() => {
            setRevision(r => r + 1);
        });
        return unsubscribe;
    }, []);

    // Load plugin bundles from backend.  A failed discovery or bundle
    // download (the server restarting: nginx answers 502, or the network
    // drops) is retried with backoff instead of leaving the page without
    // its Pro+ screens until a full reload.  Bundles already run are never
    // run twice: each registers its plugin as it executes.
    const loadPlugins = useCallback(async (executed: Set<string>): Promise<boolean> => {
        let retry = false;
        try {
            const token = localStorage.getItem('bearer_token');
            if (!token) {
                return false;
            }

            // Same-origin: the dev server / vite-preview proxy forwards /api to
            // the backend, exactly like the main axios client (baseURL: '').
            // A relative URL (rather than an absolute http://host:8080) means
            // plugin discovery + bundle loading never make a cross-origin
            // request, so no server-side CORS allow-list is needed for the UI.
            const baseURL = '';

            const response = await fetch(`${baseURL}/api/v1/plugins/bundles`, {
                headers: { ...languageHeaders(), 'Authorization': `Bearer ${token}` },
            });

            if (!response.ok) {
                // 5xx: the server is (re)starting; 4xx: nothing to retry.
                return response.status >= 500;
            }

            const data = await response.json();
            const bundles: string[] = (data.bundles || []).filter((url: string) => !executed.has(url));

            // Download every bundle at once, then run them in the server's
            // order: plugins register as they execute, so order matters, but
            // the downloads do not depend on each other.
            const scripts = await Promise.all(bundles.map(async bundleUrl => {
                try {
                    const scriptResponse = await fetch(`${baseURL}${bundleUrl}`, {
                        headers: { ...languageHeaders(), 'Authorization': `Bearer ${token}` },
                    });
                    if (!scriptResponse.ok) {
                        retry = retry || scriptResponse.status >= 500;
                        return null;
                    }
                    return await scriptResponse.text();
                } catch (err) {
                    console.warn('Failed to load plugin bundle:', bundleUrl, err);
                    retry = true;
                    return null;
                }
            }));
            scripts.forEach((scriptText, index) => {
                if (scriptText === null) return;
                // Execute the IIFE script which will call registerPlugin
                const scriptEl = document.createElement('script');
                scriptEl.textContent = scriptText;
                document.head.appendChild(scriptEl);
                scriptEl.remove();
                executed.add(bundles[index]);
            });
        } catch (err) {
            console.warn('Failed to discover plugins:', err);
            retry = true;
        } finally {
            setPluginsLoaded(true);
        }
        return retry;
    }, []);

    useEffect(() => {
        const executed = new Set<string>();
        let cancelled = false;
        let timer: ReturnType<typeof globalThis.setTimeout> | undefined;
        const attempt = async (tries: number) => {
            const again = await loadPlugins(executed);
            if (again && !cancelled && tries + 1 < PLUGIN_LOAD_MAX_TRIES) {
                const delay = Math.min(PLUGIN_RETRY_BASE_MS * 2 ** tries, PLUGIN_RETRY_MAX_MS);
                timer = globalThis.setTimeout(() => { void attempt(tries + 1); }, delay);
            }
        };
        void attempt(0);
        return () => {
            cancelled = true;
            if (timer) globalThis.clearTimeout(timer);
        };
    }, [loadPlugins]);

    // Rebuild context value when plugins change (revision triggers re-computation)
    const value: PluginContextValue = useMemo(
        () => ({
            navItems: pluginManager.getNavItems(),
            routes: pluginManager.getRoutes(),
            hostDetailTabs: pluginManager.getHostDetailTabs(),
            settingsTabs: pluginManager.getSettingsTabs(),
            navbarWidgets: pluginManager.getNavbarWidgets(),
            appBanners: pluginManager.getAppBanners(),
            pluginsLoaded,
        }),
        // ``revision`` IS the dependency that should trigger
        // re-computation here -- pluginManager's getters are not pure
        // (they read from internal registries that ``revision`` tracks
        // changes to), so the linter's "unnecessary dependency"
        // detection is wrong about this case.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [revision, pluginsLoaded]
    );

    return (
        <PluginContext.Provider value={value}>
            {children}
        </PluginContext.Provider>
    );
};
