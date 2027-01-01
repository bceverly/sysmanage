// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The last update of this package on this host failed, and why, as the
// host's agent said.  netbsd, 2026-12-26: restate's upgrade was requested
// several times and never applied; the reason (the root helper's rules
// lacked a section) reached only the agent's log.  The server keeps it on
// the package's execution log, and the row shows it until the package is
// requested again or updated.

import React from 'react';
import { Tooltip } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { UpdateFailure } from '../Services/updates';

const UpdateFailedPill: React.FC<{ failure: UpdateFailure }> = ({ failure }) => {
  const { t, i18n } = useTranslation();
  // The server's times are UTC without a zone.
  const zoned = /(Z|[+-]\d\d:\d\d)$/.test(failure.at || '') ? failure.at : `${failure.at}Z`;
  const when = failure.at ? new Date(zoned).toLocaleString(i18n.language) : '';
  const hint = when
    ? t('updates.lastFailure.hint', {
      defaultValue: 'The last update to {{version}} failed on {{time}}. Request it again once the cause is fixed.',
      version: failure.to_version, time: when,
    })
    : t('updates.lastFailure.hintNoTime', {
      defaultValue: 'The last update to {{version}} failed. Request it again once the cause is fixed.',
      version: failure.to_version,
    });
  return (
    <>
      <Tooltip title={hint}>
        <span className="updates__status-pill failed" data-testid="update-failed-pill">
          {t('updates.lastFailure.label', 'Last update failed')}
        </span>
      </Tooltip>
      {failure.error && (
        <div className="updates__status-reason" data-testid="update-failed-reason">
          {failure.error}
        </div>
      )}
    </>
  );
};

export default UpdateFailedPill;
