// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * "Use in your images" (ROADMAP 28.27): generate the cloud-init, PowerShell
 * and shell snippets that install the agent on a machine's first boot and
 * enroll it with this server.
 *
 * Multi-tenant: the snippets carry a tenant enrollment token, generated here
 * (its plaintext exists only in this response) or pasted.  Single-tenant:
 * there are no tokens, so the snippets carry nothing (the host waits for
 * approval) or an optional registration key.  Also handed to the Pro+
 * plugins through SharedDependencies, so the Tenants page's enrollment-token
 * section opens the same dialog.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import Alert from '@mui/material/Alert';
import Box from '@mui/material/Box';
import Button from '@mui/material/Button';
import CircularProgress from '@mui/material/CircularProgress';
import Dialog from '@mui/material/Dialog';
import DialogActions from '@mui/material/DialogActions';
import DialogContent from '@mui/material/DialogContent';
import DialogTitle from '@mui/material/DialogTitle';
import FormControlLabel from '@mui/material/FormControlLabel';
import MenuItem from '@mui/material/MenuItem';
import Radio from '@mui/material/Radio';
import RadioGroup from '@mui/material/RadioGroup';
import Stack from '@mui/material/Stack';
import TextField from '@mui/material/TextField';
import Typography from '@mui/material/Typography';

import FirstBootSnippetTabs from './FirstBootSnippetTabs';
import { apiErrorText } from '../utils/apiErrorText';
import {
    FirstBootContext,
    FirstBootRequest,
    FirstBootSnippets,
    firstBootSnippetsService,
} from '../Services/firstBootSnippets';

export interface FirstBootSnippetsDialogProps {
    open: boolean;
    onClose: () => void;
    /** Multi-tenant: the tenant a generated token is for (default: active). */
    tenantId?: string | null;
    /** A token the caller already holds (e.g. one just generated). */
    initialToken?: string | null;
}

type TokenMode = 'generate' | 'paste';

interface FormState {
    serverUrl: string;
    mode: TokenMode;
    label: string;
    expiresInDays: string;
    maxUses: string;
    token: string;
    registrationKey: string;
}

const optionalNumber = (value: string): number | null => (value ? Number(value) : null);

export const buildRequest = (form: FormState, ctx: FirstBootContext, tenantId?: string | null): FirstBootRequest => {
    const body: FirstBootRequest = { server_url: form.serverUrl.trim() || null };
    if (!ctx.multitenant) {
        body.registration_key = form.registrationKey.trim() || null;
        return body;
    }
    if (form.mode === 'paste') {
        body.enrollment_token = form.token.trim() || null;
        return body;
    }
    body.generate = {
        tenant_id: tenantId ?? null,
        label: form.label.trim(),
        expires_in_days: optionalNumber(form.expiresInDays),
        never_expires: !form.expiresInDays,
        max_uses: optionalNumber(form.maxUses),
    };
    return body;
};

interface FieldsProps {
    form: FormState;
    setForm: (_next: FormState) => void;
}

const TokenFields: React.FC<FieldsProps> = ({ form, setForm }) => {
    const { t } = useTranslation();
    return (
        <>
            <RadioGroup
                row
                value={form.mode}
                onChange={(e) => setForm({ ...form, mode: e.target.value as TokenMode })}
            >
                <FormControlLabel value="generate" control={<Radio />} label={t('firstBoot.newToken', 'Generate a new enrollment token')} />
                <FormControlLabel value="paste" control={<Radio />} label={t('firstBoot.pasteToken', 'Use an enrollment token I already have')} />
            </RadioGroup>
            {form.mode === 'paste' ? (
                <TextField
                    size="small"
                    fullWidth
                    label={t('firstBoot.token', 'Enrollment token')}
                    value={form.token}
                    onChange={(e) => setForm({ ...form, token: e.target.value })}
                />
            ) : (
                <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
                    <TextField
                        size="small"
                        required
                        label={t('firstBoot.tokenLabel', 'Token label')}
                        value={form.label}
                        onChange={(e) => setForm({ ...form, label: e.target.value })}
                        sx={{ flex: 1 }}
                    />
                    <TextField
                        select
                        size="small"
                        label={t('firstBoot.expires', 'Expires')}
                        value={form.expiresInDays}
                        onChange={(e) => setForm({ ...form, expiresInDays: e.target.value })}
                        sx={{ minWidth: 140 }}
                    >
                        <MenuItem value="1">{t('firstBoot.expires1', '1 day')}</MenuItem>
                        <MenuItem value="7">{t('firstBoot.expires7', '7 days')}</MenuItem>
                        <MenuItem value="30">{t('firstBoot.expires30', '30 days')}</MenuItem>
                        <MenuItem value="90">{t('firstBoot.expires90', '90 days')}</MenuItem>
                        <MenuItem value="">{t('firstBoot.expiresNever', 'Never')}</MenuItem>
                    </TextField>
                    <TextField
                        size="small"
                        type="number"
                        label={t('firstBoot.maxUses', 'Max uses')}
                        helperText={t('firstBoot.maxUsesHelp', 'Empty means unlimited')}
                        value={form.maxUses}
                        onChange={(e) => setForm({ ...form, maxUses: e.target.value })}
                        slotProps={{ htmlInput: { min: 1 } }}
                        sx={{ width: 160 }}
                    />
                </Stack>
            )}
        </>
    );
};

const SingleTenantFields: React.FC<FieldsProps> = ({ form, setForm }) => {
    const { t } = useTranslation();
    return (
        <>
            <Alert severity="info" sx={{ mb: 1.5 }}>
                {t(
                    'firstBoot.noTokenInfo',
                    'This server is single-tenant, so there is no enrollment token: new hosts appear on the Hosts page and wait for approval, like any new agent.',
                )}
            </Alert>
            <TextField
                size="small"
                fullWidth
                label={t('firstBoot.registrationKey', 'Registration key (optional)')}
                helperText={t(
                    'firstBoot.registrationKeyHelp',
                    'A registration key that approves automatically admits new hosts at once.',
                )}
                value={form.registrationKey}
                onChange={(e) => setForm({ ...form, registrationKey: e.target.value })}
            />
        </>
    );
};

const ResultNotice: React.FC<{ result: FirstBootSnippets }> = ({ result }) => {
    const { t } = useTranslation();
    if (result.token_generated && result.token) {
        return (
            <Alert severity="success" sx={{ mt: 2 }}>
                <Typography variant="body2" sx={{ mb: 1 }}>
                    {t('firstBoot.tokenShownOnce', 'The new enrollment token, shown only now (it is already in the snippets):')}
                </Typography>
                <TextField
                    value={result.token}
                    size="small"
                    fullWidth
                    slotProps={{ input: { readOnly: true } }}
                    onFocus={(e) => e.target.select()}
                />
            </Alert>
        );
    }
    if (result.requires_approval) {
        return (
            <Alert severity="info" sx={{ mt: 2 }}>
                {t('firstBoot.waitsForApproval', 'These snippets carry no credential: hosts that use them wait for approval on the Hosts page.')}
            </Alert>
        );
    }
    return null;
};

const FirstBootSnippetsDialog: React.FC<FirstBootSnippetsDialogProps> = ({ open, onClose, tenantId, initialToken }) => {
    const { t } = useTranslation();
    const [ctx, setCtx] = useState<FirstBootContext | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [result, setResult] = useState<FirstBootSnippets | null>(null);
    const [form, setForm] = useState<FormState>({
        serverUrl: '',
        mode: initialToken ? 'paste' : 'generate',
        label: t('firstBoot.tokenLabelDefault', 'Image enrollment'),
        expiresInDays: '7',
        maxUses: '',
        token: initialToken ?? '',
        registrationKey: '',
    });

    useEffect(() => {
        if (!open) {
            return;
        }
        setResult(null);
        setError(null);
        if (initialToken) {
            setForm((prev) => ({ ...prev, mode: 'paste', token: initialToken }));
        }
        firstBootSnippetsService
            .context()
            .then((loaded) => {
                setCtx(loaded);
                setForm((prev) => ({ ...prev, serverUrl: prev.serverUrl || loaded.server_url }));
            })
            .catch((err) => setError(apiErrorText(err, t('firstBoot.loadError', 'Could not load the snippet settings.'))));
    }, [open, initialToken, t]);

    const generate = async () => {
        if (!ctx) {
            return;
        }
        setBusy(true);
        setError(null);
        try {
            setResult(await firstBootSnippetsService.generate(buildRequest(form, ctx, tenantId)));
        } catch (err) {
            setError(apiErrorText(err, t('firstBoot.generateError', 'Could not generate the snippets.')));
        } finally {
            setBusy(false);
        }
    };

    const close = () => {
        // The plaintext token and the snippets leave memory with the dialog.
        setResult(null);
        setForm((prev) => ({ ...prev, token: initialToken ?? '', registrationKey: '' }));
        onClose();
    };

    const generateDisabled = busy || !ctx || (ctx.multitenant && form.mode === 'generate' && !form.label.trim());

    return (
        <Dialog open={open} onClose={close} maxWidth="md" fullWidth aria-labelledby="first-boot-title">
            <DialogTitle id="first-boot-title">{t('firstBoot.title', 'Use in your images')}</DialogTitle>
            <DialogContent>
                <Typography variant="body2" sx={{ mb: 1.5 }}>
                    {t(
                        'firstBoot.intro',
                        'Paste one of these into the images you deploy from. Each new machine installs the agent on its first boot and enrolls with this server, with no steps by hand.',
                    )}
                </Typography>
                <Alert severity="warning" sx={{ mb: 2 }}>
                    <Typography variant="body2">
                        {t(
                            'firstBoot.secretWarning',
                            'The snippets contain a secret: anyone who has them can join a machine to this server. Keep them out of public images, version control and tickets.',
                        )}
                    </Typography>
                    <Typography variant="body2" sx={{ mt: 0.5 }}>
                        {t(
                            'firstBoot.shortLivedHint',
                            'For images, prefer a token that expires soon or allows a limited number of uses, and revoke it when the image is retired.',
                        )}
                    </Typography>
                </Alert>
                {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
                {!ctx && !error && <CircularProgress size={24} />}
                {ctx && (
                    <Box>
                        <TextField
                            size="small"
                            fullWidth
                            label={t('firstBoot.serverUrl', 'Server address')}
                            helperText={t('firstBoot.serverUrlHelp', 'The address agents connect to (the same origin as this console).')}
                            value={form.serverUrl}
                            onChange={(e) => setForm({ ...form, serverUrl: e.target.value })}
                            sx={{ mb: 2 }}
                        />
                        {ctx.multitenant ? (
                            <TokenFields form={form} setForm={setForm} />
                        ) : (
                            <SingleTenantFields form={form} setForm={setForm} />
                        )}
                    </Box>
                )}
                {result && <ResultNotice result={result} />}
                {result && <FirstBootSnippetTabs snippets={result} />}
            </DialogContent>
            <DialogActions>
                <Button onClick={close}>{t('common.close', 'Close')}</Button>
                <Button variant="contained" onClick={() => { void generate(); }} disabled={generateDisabled}>
                    {t('firstBoot.generate', 'Generate snippets')}
                </Button>
            </DialogActions>
        </Dialog>
    );
};

export default FirstBootSnippetsDialog;
