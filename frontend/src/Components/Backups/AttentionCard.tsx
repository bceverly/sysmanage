// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// One Backups page card (Bryan, 2026-12-03): "surface summary information and
// stuff that is broken or needs attention, and put the everything's-fine
// stuff behind an accordion button".  A title and its actions, a one-line
// summary, what needs a look (always shown), and the healthy detail folded
// away behind Show details.  Each card remembers, per viewer, whether its
// details were left open.  A card with nothing set up yet opens itself: its
// details are then how to set it up.

import React, { useState } from 'react';
import {
    Alert, Box, Button, Chip, Collapse, Paper, Stack, Typography,
} from '@mui/material';
import type { AlertColor } from '@mui/material';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useTranslation } from 'react-i18next';
import { useReportAttention } from './backupAttention';

/** One thing that needs a look, with an optional button to act on it. */
export interface AttentionItem {
    key: string;
    severity: AlertColor;
    text: React.ReactNode;
    action?: React.ReactNode;
}

const STORE_PREFIX = 'sysmanage.backups.card.';

const readOpen = (id: string): boolean | null => {
    try {
        const value = globalThis.localStorage?.getItem(STORE_PREFIX + id);
        return value === null || value === undefined ? null : value === '1';
    } catch {
        return null;
    }
};

const writeOpen = (id: string, open: boolean): void => {
    try {
        globalThis.localStorage?.setItem(STORE_PREFIX + id, open ? '1' : '0');
    } catch {
        // private window or blocked storage: it just opens closed next time
    }
};

const RANK: Record<AlertColor, number> = { error: 3, warning: 2, info: 1, success: 0 };

/** The worst severity among the items, for the title's badge. */
export const worstSeverity = (items: AttentionItem[]): AlertColor | null =>
    items.reduce<AlertColor | null>(
        (worst, item) => (worst === null || RANK[item.severity] > RANK[worst] ? item.severity : worst),
        null,
    );

export interface AttentionCardProps {
    /** Stable id: names the remembered open/closed state and the test ids. */
    id: string;
    title: React.ReactNode;
    /** Buttons that always show, top right (Add, New...). */
    actions?: React.ReactNode;
    /** One line: counts, last success, on or off. */
    summary?: React.ReactNode;
    /** Short items that need a look, shown as alerts. */
    items?: AttentionItem[];
    /** A larger needs-a-look block (a table of the hosts in trouble). */
    attention?: React.ReactNode;
    /** How many rows of ``attention`` need a look, and how badly (the badge). */
    flag?: { count: number; severity: AlertColor };
    /** Nothing is set up yet: show the details (the setup) open. */
    autoOpen?: boolean;
    /** The details are the card itself (a paged list): never folded. */
    alwaysOpen?: boolean;
    /** The healthy detail, folded by default. */
    children?: React.ReactNode;
}

const AttentionCard: React.FC<AttentionCardProps> = ({
    id, title, actions, summary, items = [], attention, flag, autoOpen = false, alwaysOpen = false, children,
}) => {
    const { t } = useTranslation();
    const [chosen, setChosen] = useState<boolean | null>(() => readOpen(id));
    const hasDetails = children !== undefined && children !== null && children !== false;
    const fixed = autoOpen || alwaysOpen;
    const open = fixed || chosen === true;
    const flagged = flag && flag.count > 0 ? [{ key: 'flag', severity: flag.severity, text: '' }] : [];
    const worst = worstSeverity([...items, ...flagged]);
    const count = items.length + (flag && flag.count > 0 ? flag.count : 0);
    // What needs a look goes up to the page too: its Overview tab and the
    // count on this card's tab (nothing outside the Backups page).
    useReportAttention(id, title, [
        ...items.filter(item => item.severity !== 'success')
            .map(item => ({ key: item.key, severity: item.severity, text: item.text })),
        ...(flag && flag.count > 0 ? [{
            key: 'flag', severity: flag.severity, count: flag.count,
            text: t('backups.overview.flagged', '{{count}} need a look', { count: flag.count }),
        }] : []),
    ]);
    const toggle = () => {
        const next = !open;
        setChosen(next);
        writeOpen(id, next);
    };
    return (
        <Paper variant="outlined" sx={{ p: 2, mb: 3, overflowX: 'auto' }} data-testid={`backup-card-${id}`}>
            <Stack
                direction={{ xs: 'column', sm: 'row' }}
                spacing={1}
                sx={{
                    alignItems: { sm: 'center' },
                    justifyContent: "space-between",
                    mb: 1
                }}>
                <Stack direction="row" spacing={1} sx={{ alignItems: 'center', minWidth: 0 }}>
                    <Typography variant="h6" noWrap>{title}</Typography>
                    {worst && (worst === 'error' || worst === 'warning') && (
                        <Chip size="small" color={worst} data-testid={`backup-card-${id}-badge`}
                            label={t('backups.attention.needsAttention', 'Needs attention: {{count}}', { count })} />
                    )}
                </Stack>
                {actions && (
                    <Stack direction="row" spacing={1} useFlexGap sx={{ flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                        {actions}
                    </Stack>
                )}
            </Stack>
            {summary && (
                <Typography variant="body2" component="div" sx={{ color: 'text.secondary', mb: 1 }}>
                    {summary}
                </Typography>
            )}
            {items.length > 0 && (
                <Stack spacing={1} sx={{ mb: 1 }}>
                    {items.map(item => (
                        <Alert key={item.key} severity={item.severity} action={item.action}>{item.text}</Alert>
                    ))}
                </Stack>
            )}
            {attention && <Box sx={{ mb: 1 }}>{attention}</Box>}
            {hasDetails && !fixed && (
                <Button size="small" onClick={toggle} aria-expanded={open}
                    aria-controls={`backup-card-${id}-details`}
                    endIcon={open ? <ExpandLessIcon /> : <ExpandMoreIcon />}>
                    {open ? t('backups.attention.hideDetails', 'Hide details') : t('backups.attention.showDetails', 'Show details')}
                </Button>
            )}
            {hasDetails && (
                <Collapse in={open} unmountOnExit>
                    <Box id={`backup-card-${id}-details`} sx={{ pt: 1 }}>{children}</Box>
                </Collapse>
            )}
        </Paper>
    );
};

export default AttentionCard;
