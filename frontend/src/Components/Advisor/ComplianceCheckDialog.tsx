// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * What a failed compliance check is about (Bryan, 2026-11-29: "Resolve
 * compliance check CIS-5.2.1 (ssh)" said too little): its name and
 * benchmark, why it matters, what the scan found against what it expects,
 * and how to fix it -- all from the host's latest compliance scan.
 */

import React, { useEffect, useState } from 'react';
import {
    Alert,
    Box,
    Button,
    Chip,
    CircularProgress,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    IconButton,
    Stack,
    Tooltip,
    Typography,
} from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import { useTranslation } from 'react-i18next';

import { getComplianceResults, type ComplianceCheckResult } from '../../Services/complianceChecks';
import { copyToClipboard } from '../../utils/clipboard';

// A prefix check, not a regex: a whitespace run followed by ".+" backtracks.
// A prefix check, not a regex: one with "\\s*(.+)" backtracks.
const COMMAND_PREFIXES = ['Run:', 'Enable FIPS mode:'];
const commandOf = (text: string): string | null => {
    const trimmed = text.trim();
    const prefix = COMMAND_PREFIXES.find((p) => trimmed.startsWith(p));
    const command = prefix ? trimmed.slice(prefix.length).trim() : '';
    return command || null;
};

const Field: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
    <Box sx={{ mb: 1.5 }}>
        <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block' }}>{label}</Typography>
        {children}
    </Box>
);

const ComplianceCheckDialog: React.FC<{ hostId: string; ruleId: string; onClose: () => void }> = ({
    hostId, ruleId, onClose,
}) => {
    const { t } = useTranslation();
    const [check, setCheck] = useState<ComplianceCheckResult | null | undefined>(undefined);
    const [failed, setFailed] = useState(false);
    const [copied, setCopied] = useState(false);

    useEffect(() => {
        let live = true;
        getComplianceResults(hostId)
            .then(results => { if (live) setCheck(results.find(r => r.rule_id === ruleId) ?? null); })
            .catch(() => { if (live) setFailed(true); });
        return () => { live = false; };
    }, [hostId, ruleId]);

    const command = check?.remediation ? commandOf(check.remediation) : null;
    const copy = () => {
        if (!command) return;
        void copyToClipboard(command).then(ok => setCopied(ok)).catch(() => undefined);
    };

    return (
        <Dialog open onClose={onClose} fullWidth maxWidth="sm">
            <DialogTitle>{check?.rule_name ?? ruleId}</DialogTitle>
            <DialogContent>
                {check === undefined && !failed && <CircularProgress size={24} />}
                {failed && (
                    <Alert severity="error">
                        {t('advisor.check.loadFailed', 'The details of this check could not be loaded.')}
                    </Alert>
                )}
                {check === null && (
                    <Alert severity="info">
                        {t('advisor.check.notInScan', "This check is not in the host's latest compliance scan.")}
                    </Alert>
                )}
                {check && (
                    <>
                        <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', mb: 2 }}>
                            <Chip size="small" label={ruleId} />
                            {check.benchmark && <Chip size="small" variant="outlined" label={check.benchmark} />}
                            {check.severity && (
                                <Chip size="small" variant="outlined"
                                    color={check.severity === 'critical' || check.severity === 'high' ? 'error' : 'warning'}
                                    label={check.severity} />
                            )}
                            {check.category && <Chip size="small" variant="outlined" label={check.category} />}
                        </Stack>
                        {check.description && (
                            <Field label={t('advisor.check.why', 'Why it matters')}>
                                <Typography variant="body2">{check.description}</Typography>
                            </Field>
                        )}
                        <Field label={t('advisor.check.found', 'Found on this host')}>
                            <Typography variant="body2" sx={{ fontFamily: 'monospace', wordBreak: 'break-word' }}>
                                {check.actual_value ?? '-'}
                            </Typography>
                        </Field>
                        <Field label={t('advisor.check.expected', 'Expected')}>
                            <Typography variant="body2" sx={{ fontFamily: 'monospace', wordBreak: 'break-word' }}>
                                {check.expected_value ?? '-'}
                            </Typography>
                        </Field>
                        {check.remediation && (
                            <Field label={t('advisor.check.fix', 'How to fix it')}>
                                <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
                                    <Typography variant="body2" sx={{ fontFamily: command ? 'monospace' : undefined }}>
                                        {command ?? check.remediation}
                                    </Typography>
                                    {command && (
                                        <Tooltip title={copied ? t('advisor.check.copied', 'Copied') : t('advisor.check.copy', 'Copy the command')}>
                                            <IconButton size="small" onClick={copy}
                                                aria-label={t('advisor.check.copy', 'Copy the command')}>
                                                <ContentCopyIcon fontSize="small" />
                                            </IconButton>
                                        </Tooltip>
                                    )}
                                </Stack>
                            </Field>
                        )}
                    </>
                )}
            </DialogContent>
            <DialogActions>
                <Button onClick={onClose}>{t('common.close', 'Close')}</Button>
            </DialogActions>
        </Dialog>
    );
};

export default ComplianceCheckDialog;
