// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Until a threat model exists, every page says so (Bryan, 2026-12-04: "put an
// annoying reminder at the top of every page that links them to it until they
// do").  Without one the posture checks are not assessed and the CVE refresh
// interval cannot follow the installation's exposure.  No dismiss button: the
// questionnaire is the only way to clear it.
//
// Shown only where the answer is KNOWN to be "no threat model": signed out, an
// unlicensed Advisor (the API refuses) or a failed check says nothing.  Only an
// administrator can save the questionnaire, so others are told whom to ask.

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useLocation, useNavigate } from 'react-router';
import { Alert, AlertTitle, Box, Button } from '@mui/material';
import { postureService } from '../Services/postureService';
import { getUserPermissions } from '../Services/permissions';

/** Where the button goes: the Advisor's Posture tab, questionnaire open. */
export const THREAT_MODEL_WIZARD = '/advisor?tab=posture&start=1';

const HEIGHT_VAR = '--threat-model-banner-height';

const ThreatModelBanner: React.FC = () => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const { pathname, search } = useLocation();
    const [missing, setMissing] = useState(false);
    const [isAdmin, setIsAdmin] = useState(false);
    const ref = useRef<HTMLDivElement>(null);

    const check = useCallback(async () => {
        if (!localStorage.getItem('bearer_token')) {
            setMissing(false);
            return;
        }
        try {
            const model = await postureService.getThreatModel();
            const none = model.current === null;
            setMissing(none);
            if (none) {
                setIsAdmin(Boolean((await getUserPermissions()).is_admin));
            }
        } catch {
            setMissing(false);  // unlicensed, signed out, or the server is away
        }
    }, []);

    // On every page change (it goes away once the questionnaire is saved) and
    // once a minute.
    useEffect(() => {
        void check();
    }, [check, pathname, search]);
    useEffect(() => {
        const timer = globalThis.setInterval(() => void check(), 60000);
        return () => globalThis.clearInterval(timer);
    }, [check]);

    // Reserve its height so it pushes the page down instead of covering it.
    useEffect(() => {
        const root = document.documentElement;
        const clear = () => root.style.setProperty(HEIGHT_VAR, '0px');
        if (!missing || !ref.current) {
            clear();
            return clear;
        }
        root.style.setProperty(HEIGHT_VAR, `${ref.current.offsetHeight}px`);
        return clear;
    }, [missing, isAdmin]);

    if (!missing) {
        return null;
    }
    return (
        <Box
            ref={ref}
            data-testid="threat-model-banner"
            sx={{
                // Below the navbar and the migration banner, above the page.
                position: 'fixed',
                top: 'calc(var(--security-banner-height, 0px) + var(--navbar-height, 7rem) + var(--migration-banner-height, 0px))',
                left: 0,
                right: 0,
                zIndex: 998,
            }}
        >
            <Alert
                severity="warning"
                variant="filled"
                sx={{ borderRadius: 0 }}
                action={isAdmin ? (
                    <Button color="inherit" variant="outlined" size="small"
                        onClick={() => navigate(THREAT_MODEL_WIZARD)}>
                        {t('threatModelBanner.start', 'Describe your installation')}
                    </Button>
                ) : undefined}
            >
                <AlertTitle>{t('threatModelBanner.title', 'No threat model yet')}</AlertTitle>
                {isAdmin
                    ? t('threatModelBanner.adminText',
                        'SysManage does not know what your installation faces, so its posture checks are not assessed and its defaults cannot match your risk. Answering the questionnaire takes a few minutes.')
                    : t('threatModelBanner.userText',
                        'SysManage does not know what your installation faces, so its posture checks are not assessed. Ask an administrator to answer the threat model questionnaire on the Advisor page.')}
            </Alert>
        </Box>
    );
};

export default ThreatModelBanner;
