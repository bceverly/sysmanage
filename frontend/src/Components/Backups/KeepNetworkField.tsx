// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * Whose network settings a whole-host restore keeps (ROADMAP 27.2): the
 * machine's own, or the snapshot's.  Every whole-host restore dialog asks;
 * onto another machine the default keeps the machine's own, so a fixed
 * address the old host had is not on two live hosts at once.
 */

import React from 'react';
import { useTranslation } from 'react-i18next';

import Box from '@mui/material/Box';
import Checkbox from '@mui/material/Checkbox';
import FormControlLabel from '@mui/material/FormControlLabel';
import Typography from '@mui/material/Typography';

const KeepNetworkField: React.FC<{
  checked: boolean;
  onChange: (next: boolean) => void;
  /** The machine is installed first: its network is the installer's. */
  installed?: boolean;
}> = ({ checked, onChange, installed }) => {
  const { t } = useTranslation();
  return (
    <Box>
      <FormControlLabel control={<Checkbox checked={checked} onChange={(e) => onChange(e.target.checked)} />}
        label={installed
          ? t('backups.keepNetwork.installed', 'Keep the network settings the installer sets up, not the snapshot\'s')
          : t('backups.keepNetwork.onto', 'Keep the network settings of the host restored onto, not the snapshot\'s')} />
      <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', ml: 4 }}>
        {t('backups.keepNetwork.help', 'If you clear this box, the snapshot\'s network settings are restored as well, including any fixed address the old host had.')}
      </Typography>
    </Box>
  );
};

export default KeepNetworkField;
