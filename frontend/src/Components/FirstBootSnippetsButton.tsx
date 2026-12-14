// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

/**
 * The Hosts page's entry point to "Use in your images" (ROADMAP 28.27).
 * Shown to whoever may generate the snippets: Approve Host Registration on a
 * single-tenant server, Manage Tenants on a multi-tenant one (the server
 * decides which applies and refuses the other).
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';

import Button from '@mui/material/Button';
import CloudUploadIcon from '@mui/icons-material/CloudUpload';

import FirstBootSnippetsDialog from './FirstBootSnippetsDialog';
import { hasPermission, SecurityRoles } from '../Services/permissions';

const FirstBootSnippetsButton: React.FC = () => {
    const { t } = useTranslation();
    const [allowed, setAllowed] = useState(false);
    const [open, setOpen] = useState(false);

    useEffect(() => {
        let live = true;
        Promise.all([
            hasPermission(SecurityRoles.APPROVE_HOST_REGISTRATION),
            hasPermission(SecurityRoles.MANAGE_TENANTS),
        ])
            .then(([approve, tenants]) => { if (live) setAllowed(approve || tenants); })
            .catch(() => { if (live) setAllowed(false); });
        return () => { live = false; };
    }, []);

    if (!allowed) {
        return null;
    }
    return (
        <>
            <Button
                variant="outlined"
                size="small"
                startIcon={<CloudUploadIcon />}
                onClick={() => setOpen(true)}
                sx={{ mr: 1, whiteSpace: 'nowrap' }}
            >
                {t('firstBoot.button', 'Use in your images')}
            </Button>
            <FirstBootSnippetsDialog open={open} onClose={() => setOpen(false)} />
        </>
    );
};

export default FirstBootSnippetsButton;
