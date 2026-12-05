// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The Backups page's tabs and what needs attention on each (Bryan,
// 2026-12-03: the page had grown to fourteen stacked sections).  Every card
// stays mounted on its tab, hidden when the tab is not shown, so each loads
// its data once as before; the card reports what needs a look up to the page
// through this context, and the page turns the reports into the Overview tab
// and the count on each tab's label.

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import type { AlertColor } from '@mui/material';

export const BACKUP_TABS = ['overview', 'hosts', 'storage', 'restores', 'cloud', 'jobs'] as const;
export type BackupTab = typeof BACKUP_TABS[number];

export const isBackupTab = (value: string | null): value is BackupTab =>
    value !== null && (BACKUP_TABS as readonly string[]).includes(value);

/** One thing that needs a look, as the Overview shows it. */
export interface AttentionEntry {
    key: string;
    severity: AlertColor;
    text: React.ReactNode;
    /** How many things this line stands for ("Failed: 3" is three hosts);
     *  the tab badges add these, so a badge matches the numbers it sums. */
    count?: number;
}

/** What one card (or the page itself) reports. */
export interface AttentionReport {
    tab: BackupTab;
    title: React.ReactNode;
    items: AttentionEntry[];
    /** A card still loading (``useAttentionLoading``): no items, never
     *  counted, but the Overview must not say all is clear while it waits. */
    pending?: boolean;
}

type Report = (id: string, report: AttentionReport | null) => void;

const ReportContext = createContext<Report | null>(null);
const TabContext = createContext<BackupTab | null>(null);

/** The page's store of every card's report, keyed by card id. */
export const useAttentionStore = (): [Record<string, AttentionReport>, Report] => {
    const [reports, setReports] = useState<Record<string, AttentionReport>>({});
    const report = useCallback<Report>((id, next) => {
        setReports(current => {
            if (next === null || (next.items.length === 0 && !next.pending)) {
                if (!(id in current)) return current;
                const rest = { ...current };
                delete rest[id];
                return rest;
            }
            return { ...current, [id]: next };
        });
    }, []);
    return [reports, report];
};

export const AttentionProvider: React.FC<{ report: Report; children: React.ReactNode }> = ({ report, children }) => (
    <ReportContext.Provider value={report}>{children}</ReportContext.Provider>
);

/** Everything inside belongs to ``tab``: its cards report under it. */
export const TabScope: React.FC<{ tab: BackupTab; children: React.ReactNode }> = ({ tab, children }) => (
    <TabContext.Provider value={tab}>{children}</TabContext.Provider>
);

const signature = (items: AttentionEntry[]): string =>
    items.map(i => `${i.key}:${i.severity}:${i.count ?? 1}:${typeof i.text === 'string' ? i.text : ''}`).join('|');

/** Report ``items`` (only what needs a look) as card ``id`` on its tab.
 *  Outside the Backups page (a card rendered alone) it does nothing. */
export const useReportAttention = (id: string, title: React.ReactNode, items: AttentionEntry[]): void => {
    const report = useContext(ReportContext);
    const tab = useContext(TabContext);
    const latest = useRef({ title, items });
    latest.current = { title, items };
    const sig = signature(items);
    useEffect(() => {
        if (!report || !tab) return;
        report(id, { tab, ...latest.current });
    }, [report, tab, id, sig]);
    useEffect(() => () => {
        if (report) report(id, null);
    }, [report, id]);
};

// A pending marker has its own key, so it never replaces the card's report.
const pendingKey = (id: string): string => `${id}#loading`;

/** Mark card ``id`` as still loading while ``loading`` is true (Bryan,
 *  2026-12-05: the Overview said all was clear before the cards had loaded).
 *  The marker is cleared when ``loading`` turns false and on unmount, and
 *  never adds to a count.  Outside the Backups page it does nothing. */
export const useAttentionLoading = (id: string, loading: boolean): void => {
    const report = useContext(ReportContext);
    const tab = useContext(TabContext);
    const key = pendingKey(id);
    useEffect(() => {
        if (!report) return;
        report(key, loading ? { tab: tab ?? 'overview', title: '', items: [], pending: true } : null);
    }, [report, tab, key, loading]);
    useEffect(() => () => {
        if (report) report(key, null);
    }, [report, key]);
};

/** The same marker as a component, for a parent that holds the store
 *  itself (the page, while it asks which cards this user may see). */
export const AttentionLoading: React.FC<{ id: string; loading: boolean }> = ({ id, loading }) => {
    useAttentionLoading(id, loading);
    return null;
};

/** A card's first load: pending while ``active`` (licensed, permitted)
 *  until the returned callback is called, which a card calls when its
 *  first load has finished OR failed, so a failure never holds back the
 *  all-clear.  Later refreshes do not mark it pending again. */
export const useFirstLoad = (id: string, active: boolean): (() => void) => {
    const [settled, setSettled] = useState(false);
    useAttentionLoading(id, active && !settled);
    return useCallback(() => setSettled(true), []);
};

/** Is any card on the page still loading? */
export const anyPending = (reports: Record<string, AttentionReport>): boolean =>
    Object.values(reports).some(r => r.pending);

/** The reports that carry items (not pending markers). */
export const readyReports = (reports: Record<string, AttentionReport>): [string, AttentionReport][] =>
    Object.entries(reports).filter(([, r]) => !r.pending);

/** How many items need a look on each tab (the Overview counts them all). */
export const useTabCounts = (reports: Record<string, AttentionReport>): Record<BackupTab, number> =>
    useMemo(() => {
        const counts = Object.fromEntries(BACKUP_TABS.map(tab => [tab, 0])) as Record<BackupTab, number>;
        for (const [, r] of readyReports(reports)) {
            const n = r.items.reduce((sum, item) => sum + (item.count ?? 1), 0);
            counts[r.tab] += n;
            counts.overview += n;
        }
        return counts;
    }, [reports]);
