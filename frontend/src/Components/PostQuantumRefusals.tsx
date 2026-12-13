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

const PostQuantumRefusals: React.FC<Props> = ({ refused, canChange, saving, onClear }) => {
    const { t } = useTranslation();
    if (refused.length === 0) return null;
    return (
        <Box sx={{ mt: 2 }} data-testid="post-quantum-refused">
            <Alert
                severity="error"
                action={canChange ? (
                    <Button color="inherit" size="small" disabled={saving} onClick={onClear}
                        sx={{ whiteSpace: 'nowrap', flexShrink: 0 }}>
                        {t('postQuantum.refused.clear', 'Clear the list')}
                    </Button>
                ) : undefined}
            >
                <AlertTitle>{t('postQuantum.refused.title', 'Classical connections refused')}</AlertTitle>
                {t('postQuantum.refused.text', 'These agents tried to connect with classical key exchange in the last 7 days and were refused. Treat one you do not recognize as a threat. For a host you know, such as a laptop that was away, allow classical connections, upgrade its agent, then refuse classical connections again.')}
                <List dense>
                    {refused.map((row) => (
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
            </Alert>
        </Box>
    );
};

export default PostQuantumRefusals;
