// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// "Windows Insider" on a host that gets Microsoft's preview builds, with an
// information icon whose hover text says what that means for its updates and
// its vulnerability data (2026-12-20).  Safety information: shown whatever
// the license, on the host list, the host page, its updates and OS upgrades.
// Plugins reach it through __SYSMANAGE_SHARED__.components.

import React from 'react';
import { Box, Chip, Tooltip } from '@mui/material';
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';

/** The host API's ``windows_insider`` (backend/services/windows_insider.py). */
export interface WindowsInsiderInfo {
    channel?: string | null;
    preview_builds?: boolean;
    leaving_at_next_release?: boolean;
}

/** What being a Windows Insider host means, in plain words. */
export const windowsInsiderHelp = (t: TFunction, insider: WindowsInsiderInfo): string => {
    if (insider.preview_builds === false) {
        return t(
            'windowsInsider.releasePreview',
            'This host is in the Windows Insider Release Preview channel: it gets upcoming Windows updates and versions early, but they are released builds that Microsoft services, so security fixes apply and its vulnerabilities are graded as usual.',
        );
    }
    const intro = insider.channel
        ? t(
              'windowsInsider.previewIntroChannel',
              'This host gets Windows Insider preview builds ({{channel}} channel) from Microsoft instead of the released Windows versions.',
              { channel: insider.channel },
          )
        : t(
              'windowsInsider.previewIntro',
              'This host gets Windows Insider preview builds from Microsoft instead of the released Windows versions.',
          );
    const leave = insider.leaving_at_next_release
        ? t(
              'windowsInsider.leaving',
              'It is set to leave the Insider program when the next version of Windows is released.',
          )
        : t(
              'windowsInsider.howToLeave',
              'To return to a released Windows version, set it to stop getting preview builds when the next version is released, or reinstall a released version.',
          );
    return [
        intro,
        t(
            'windowsInsider.previewSecurity',
            'Microsoft publishes no security fixes or CVE data for Insider builds, so its vulnerabilities cannot be graded.',
        ),
        t(
            'windowsInsider.previewUpdates',
            'Windows Update offers it new preview builds and updates for those builds, not the monthly updates of the released versions; SysManage lists and installs what Windows Update offers.',
        ),
        leave,
    ].join(' ');
};

interface WindowsInsiderBadgeProps {
    insider?: WindowsInsiderInfo | null;
    /** Extra styles for the wrapper. */
    sx?: Record<string, unknown>;
}

const WindowsInsiderBadge: React.FC<WindowsInsiderBadgeProps> = ({ insider, sx }) => {
    const { t } = useTranslation();
    if (!insider) {
        return null;
    }
    const name = t('windowsInsider.badge', 'Windows Insider');
    const label = insider.channel ? `${name} (${insider.channel})` : name;
    const help = windowsInsiderHelp(t, insider);
    return (
        <Box
            component="span"
            data-testid="windows-insider-badge"
            sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5, verticalAlign: 'middle', ...sx }}
        >
            <Chip
                label={label}
                color={insider.preview_builds === false ? 'info' : 'warning'}
                size="small"
            />
            <Tooltip title={help} arrow>
                <InfoOutlinedIcon
                    fontSize="small"
                    color="action"
                    tabIndex={0}
                    aria-label={help}
                    data-testid="windows-insider-info"
                />
            </Tooltip>
        </Box>
    );
};

export default WindowsInsiderBadge;
