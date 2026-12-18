// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Classical agent connections refused while classical connections are
// refused (28.18; Bryan, 2026-12-10).  Each one is either a threat to look
// into or a host the admin knows (a laptop that was away): for that one,
// allow classical connections, upgrade its agent, and refuse them again.

import React from 'react';
import { Alert, AlertTitle, Box, Button, List, ListItem, ListItemText } from '@mui/material';
import { useTranslation } from 'react-i18next';

import { PostQuantumRefusal } from '../Services/postQuantum';

interface Props {
    refused: PostQuantumRefusal[];
    canChange: boolean;
    saving: boolean;
    onClear: () => void;
}

const when = (value?: string | null): string => (value ? new Date(value).toLocaleString() : '');

const RefusalList: React.FC<{ rows: PostQuantumRefusal[] }> = ({ rows }) => {
    const { t } = useTranslation();
    return (
        <List dense>
            {rows.map((row) => (
                <ListItem key={`${row.host_id ?? ''}|${row.address ?? ''}|${row.name ?? ''}`} disableGutters>
                    <ListItemText
                        primary={row.name || row.host_id || row.address || t('postQuantum.refused.noName', 'no name given')}
                        secondary={[
                            row.verified
                                ? t('postQuantum.refused.known', 'known host')
                                : t('postQuantum.refused.unverified', 'not a verified host'),
                            row.address,
                            t('postQuantum.refused.lastSeen', 'last tried {{when}}', { when: when(row.last_seen) }),
                            t('postQuantum.refused.attempts', 'attempts: {{attempts}}', { attempts: row.count }),
                        ].filter(Boolean).join(', ')}
                    />
                </ListItem>
            ))}
        </List>
    );
};

// Agents that proved their host identity get the red panel: one of the
// fleet's own hosts was refused.  Clients that never did (on production
// 2026-12-18, an internet scanner probing /ws once a day) are listed apart,
// calmly: they reached no host and no data.
const PostQuantumRefusals: React.FC<Props> = ({ refused, canChange, saving, onClear }) => {
    const { t } = useTranslation();
    if (refused.length === 0) return null;
    const agents = refused.filter((row) => row.verified);
    const others = refused.filter((row) => !row.verified);
    const clearButton = canChange ? (
        <Button color="inherit" size="small" disabled={saving} onClick={onClear}
            sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
            {agents.length > 0 && others.length > 0
                ? t('postQuantum.refused.clearBoth', 'Clear both lists')
                : t('postQuantum.refused.clear', 'Clear the list')}
        </Button>
    ) : undefined;
    return (
        <Box sx={{ mt: 2 }} data-testid="post-quantum-refused">
            {agents.length > 0 && (
                <Alert severity="error" action={clearButton} data-testid="post-quantum-refused-agents">
                    <AlertTitle>{t('postQuantum.refused.title', 'Classical connections refused')}</AlertTitle>
                    {t('postQuantum.refused.text', 'These agents tried to connect with classical key exchange in the last 7 days and were refused. Treat one you do not recognize as a threat. For a host you know, such as a laptop that was away, allow classical connections, upgrade its agent, then refuse classical connections again.')}
                    <RefusalList rows={agents} />
                </Alert>
            )}
            {others.length > 0 && (
                <Alert severity="info" action={agents.length > 0 ? undefined : clearButton}
                    sx={{ mt: agents.length > 0 ? 2 : 0 }} data-testid="post-quantum-refused-unidentified">
                    <AlertTitle>{t('postQuantum.refused.unidentifiedTitle', 'Unidentified clients refused')}</AlertTitle>
                    {t('postQuantum.refused.unidentifiedText', 'These clients offered classical key exchange in the last 7 days but never proved they are one of your agents. They are usually internet scanners, and they reached no host and no data. Look into one only if it comes from an address you know.')}
                    <RefusalList rows={others} />
                </Alert>
            )}
        </Box>
    );
};

export default PostQuantumRefusals;
