// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The "save your backup codes" panel: the plaintext codes the server
 * returned exactly once (authenticator-app enrollment, a new set, or the
 * first passkey), and a Done button that stays disabled until the user
 * confirms they saved them.  Shared by the authenticator-app card and the
 * passkeys card.
 */

import React, { useState } from 'react';
import { Alert, Box, Button, Card, CardContent, Checkbox, FormControlLabel, Stack, Typography } from '@mui/material';
import KeyIcon from '@mui/icons-material/Key';
import { useTranslation } from 'react-i18next';

interface BackupCodesPanelProps {
  codes: string[];
  onDone: () => void;
  /** What a code stands in for; the authenticator app's wording when absent. */
  warning?: string;
}

const BackupCodesPanel: React.FC<BackupCodesPanelProps> = ({ codes, onDone, warning }) => {
  const { t } = useTranslation();
  const [acknowledged, setAcknowledged] = useState(false);
  return (
    <Card variant="outlined" sx={{ mb: 3 }} data-testid="backup-codes-panel">
      <CardContent>
        <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 2 }}>
          <KeyIcon color="warning" />
          <Typography variant="h6">{t('mfa.backupCodesTitle', 'Save your backup codes')}</Typography>
        </Stack>
        <Alert severity="warning" sx={{ mb: 2 }}>
          {warning ??
            t(
              'mfa.backupCodesWarning',
              'These one-time backup codes will not be shown again. Save them in a password manager or print them. Each code works once if you lose access to your authenticator.',
            )}
        </Alert>
        <Box
          sx={{
            fontFamily: 'monospace',
            backgroundColor: 'gray.100',
            p: 2,
            borderRadius: 1,
            mb: 2,
            display: 'grid',
            gridTemplateColumns: 'repeat(2, 1fr)',
            gap: 1,
          }}
        >
          {codes.map((code) => (
            <Box key={code}>{code}</Box>
          ))}
        </Box>
        <FormControlLabel
          control={<Checkbox checked={acknowledged} onChange={(e) => setAcknowledged(e.target.checked)} />}
          label={t('mfa.backupCodesConfirm', "I've saved these codes in a safe place")}
        />
        <Box>
          <Button variant="contained" disabled={!acknowledged} onClick={onDone}>
            {t('mfa.done', 'Done')}
          </Button>
        </Box>
      </CardContent>
    </Card>
  );
};

export default BackupCodesPanel;
