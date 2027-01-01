// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The three generated first-boot snippets (ROADMAP 28.27), one tab each, with
 * a copy button.  Each copy is audit-logged: the snippet carries a secret.
 */

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';

import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import Tab from '@mui/material/Tab';
import Tabs from '@mui/material/Tabs';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';

import { FirstBootSnippets, SnippetKind, firstBootSnippetsService } from '../Services/firstBootSnippets';
import { copyToClipboard } from '../utils/clipboard';

interface Props {
    snippets: FirstBootSnippets;
}

const KINDS: SnippetKind[] = ['cloud_config', 'powershell', 'shell'];

const FirstBootSnippetTabs: React.FC<Props> = ({ snippets }) => {
    const { t } = useTranslation();
    const [tab, setTab] = useState(0);
    const [copied, setCopied] = useState<SnippetKind | null>(null);
    const [copyFailed, setCopyFailed] = useState(false);

    const labels: Record<SnippetKind, string> = {
        cloud_config: t('firstBoot.tabLinux', 'Linux (cloud-init)'),
        powershell: t('firstBoot.tabWindows', 'Windows (PowerShell)'),
        shell: t('firstBoot.tabShell', 'Shell script (BSD, macOS, kickstart)'),
    };
    const help: Record<SnippetKind, string> = {
        cloud_config: t(
            'firstBoot.helpLinux',
            'User data for any cloud-init image: it detects the distribution, installs the agent from the matching repository and starts it.',
        ),
        powershell: t(
            'firstBoot.helpWindows',
            'Run once as an administrator, for example from SetupComplete.cmd or an unattend.xml FirstLogonCommands entry. It checks the installer\'s SHA-256 before installing it.',
        ),
        shell: t(
            'firstBoot.helpShell',
            'Run once as root, for example from a kickstart or preseed %post section, a BSD install hook or a macOS deployment tool.',
        ),
    };

    const kind = KINDS[tab];
    const text = snippets[kind];

    const copy = async () => {
        setCopyFailed(false);
        if (!(await copyToClipboard(text))) {
            setCopyFailed(true);
            return;
        }
        setCopied(kind);
        // Best effort: a failed audit call must not look like a failed copy.
        firstBootSnippetsService.copied(kind).catch(() => undefined);
    };

    return (
        <Box sx={{ mt: 2 }}>
            <Tabs
                value={tab}
                onChange={(_e, value: number) => { setTab(value); setCopied(null); }}
                variant="scrollable"
                aria-label={t('firstBoot.tabsLabel', 'First-boot snippets')}
            >
                {KINDS.map((k) => (
                    <Tab key={k} label={labels[k]} id={`first-boot-tab-${k}`} />
                ))}
            </Tabs>
            <Typography variant="body2" sx={{ color: 'text.secondary', mt: 1.5, mb: 1 }}>
                {help[kind]}
            </Typography>
            <TextField
                value={text}
                multiline
                fullWidth
                minRows={10}
                maxRows={22}
                slotProps={{
                    input: { readOnly: true, sx: { fontFamily: 'monospace', fontSize: '0.8rem' } },
                    htmlInput: { 'aria-label': labels[kind], 'data-testid': `first-boot-${kind}` },
                }}
            />
            <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mt: 1 }}>
                <Button variant="contained" startIcon={<ContentCopyIcon />} onClick={() => { void copy(); }}>
                    {copied === kind ? t('common.copied', 'Copied') : t('common.copy', 'Copy')}
                </Button>
                {copyFailed && (
                    <Typography variant="body2" color="error">
                        {t('firstBoot.copyFailed', 'Could not copy; select the text and copy it by hand.')}
                    </Typography>
                )}
            </Box>
        </Box>
    );
};

export default FirstBootSnippetTabs;
