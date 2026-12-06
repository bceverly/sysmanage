// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Publish the fixed navbar's real height as --navbar-height.
 *
 * The banners under the navbar (Pro+ engine updates, threat model,
 * post-quantum) and the page's top padding used to assume it was 7rem tall.
 * It is not always: its rows wrap with the window width, the language and the
 * chips beside the logo, and a banner placed at 7rem then lay over the menu
 * bar (2026-12-06).  So the navbar measures itself, on every resize.  Without
 * ResizeObserver (tests, very old browsers) it is measured once.
 */

import { useCallback, useRef } from 'react';

export const NAVBAR_HEIGHT_VAR = '--navbar-height';

export function useNavbarHeight(): (element: HTMLElement | null) => void {
    const observer = useRef<ResizeObserver | null>(null);
    return useCallback((element: HTMLElement | null) => {
        observer.current?.disconnect();
        observer.current = null;
        const root = document.documentElement;
        if (!element) {
            // No navbar (signed out): back to the stylesheet's default.
            root.style.removeProperty(NAVBAR_HEIGHT_VAR);
            return;
        }
        const publish = () => root.style.setProperty(NAVBAR_HEIGHT_VAR, `${element.offsetHeight}px`);
        publish();
        if (typeof ResizeObserver !== 'undefined') {
            observer.current = new ResizeObserver(publish);
            observer.current.observe(element);
        }
    }, []);
}
