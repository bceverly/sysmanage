// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// A cleanup policy's runs, fleet by fleet (ROADMAP 27.8 S5): each fleet's
// hosts -- planned, what the policy held back, removed, waiting for a
// window or proving itself -- and why a halted run stopped, with Resume and
// Cancel (each asks for a reason).

import React from 'react';
import { Alert, Box, Button, Chip, Stack, Typography } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { CleanupRollout, CleanupRolloutStage } from '../../Services/cleanupPolicies';
import { formatUTCTimestamp } from '../../utils/dateUtils';
import { formatBytes } from '../Backups/backupLabels';
import {
  fleetStatusLabel,
  rolloutStatusColor,
  rolloutStatusLabel,
} from '../AutoUpdates/autoUpdateLabels';
import { haltLabel, hostStepLabel, refusalLabel } from './cleanupLabels';

const Fleet: React.FC<{ stage: CleanupRolloutStage; report: boolean }> = ({ stage, report }) => {
  const { t } = useTranslation();
  const counts = stage.counts;
  return (
    <Box sx={{ pl: 1, borderLeft: 2, borderColor: 'divider', mb: 1 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
        <Typography variant="body2">
          {stage.remaining ? t('autoUpdates.fleet.remaining', 'The remaining hosts') : stage.name}
        </Typography>
        <Chip size="small" label={fleetStatusLabel(t, stage.status)} />
        {counts && stage.status !== 'pending' && (
          <Typography variant="caption" sx={{ color: 'text.secondary' }}>
            {report
              ? t('cleanupPolicies.fleet.reportCounts', '{{done}} planned, {{inFlight}} waiting, {{other}} skipped', {
                  done: counts.cleaned ?? 0,
                  inFlight: counts.in_flight ?? 0,
                  other: counts.other ?? 0,
                })
              : t(
                  'cleanupPolicies.fleet.counts',
                  '{{done}} cleaned up, {{failed}} failed, {{inFlight}} in progress, {{proving}} proving themselves, {{other}} skipped',
                  {
                    done: counts.cleaned ?? 0,
                    failed: counts.failed ?? 0,
                    inFlight: counts.in_flight ?? 0,
                    proving: counts.proving ?? 0,
                    other: counts.other ?? 0,
                  },
                )}
          </Typography>
        )}
        {stage.soak_until && stage.status === 'running' && (
          <Typography variant="caption">
            {t('autoUpdates.fleet.soakUntil', 'soak time ends {{when}}', {
              when: formatUTCTimestamp(stage.soak_until, '--'),
            })}
          </Typography>
        )}
      </Stack>
      {stage.status !== 'pending' &&
        stage.hosts.map((host) => (
          <Stack key={host.host_id} direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', mt: 0.5 }}>
            <Typography variant="body2">{host.hostname ?? host.host_id}</Typography>
            <Chip size="small" variant="outlined" label={hostStepLabel(t, host.plan_status, host.apply_status)} />
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              {t('cleanupPolicies.host.summary', '{{planned}} in the plan, {{held}} held back, {{removed}} removed, frees {{bytes}}', {
                planned: host.planned,
                held: host.held.length,
                removed: host.removed,
                bytes: formatBytes(host.reclaimable_bytes),
              })}
            </Typography>
            {(host.plan_error || host.apply_error) && (
              <Typography variant="caption" color="error">
                {refusalLabel(t, host.apply_error ?? host.plan_error)}
              </Typography>
            )}
          </Stack>
        ))}
    </Box>
  );
};

interface Props {
  rollouts: CleanupRollout[];
  onAct: (rollout: CleanupRollout, action: 'resume' | 'cancel') => void;
}

const CleanupRollouts: React.FC<Props> = ({ rollouts, onAct }) => {
  const { t } = useTranslation();
  const culprits = (rollout: CleanupRollout) => {
    const byId = new Map<string, string>();
    rollout.stages.forEach((s) => s.hosts.forEach((h) => byId.set(h.host_id, h.hostname ?? h.host_id)));
    return (rollout.halt_detail.culprits ?? []).map((id) => byId.get(id) ?? id).join(', ');
  };
  return (
    <Stack spacing={2}>
      {rollouts.map((rollout) => (
        <Box key={rollout.id}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', mb: 1 }}>
            <Typography variant="subtitle2">{rollout.policy_name}</Typography>
            <Chip size="small" color={rolloutStatusColor(rollout.status)} label={rolloutStatusLabel(t, rollout.status)} />
            {rollout.mode === 'report' && (
              <Chip size="small" variant="outlined" label={t('cleanupPolicies.reportOnly', 'Report only')} />
            )}
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              {t('autoUpdates.rollout.started', 'started {{when}}', {
                when: formatUTCTimestamp(rollout.started_at ?? '', '--'),
              })}
            </Typography>
            {rollout.status === 'halted' && (
              <Button size="small" variant="outlined" onClick={() => onAct(rollout, 'resume')}>
                {t('autoUpdates.rollout.resume', 'Resume')}
              </Button>
            )}
            {(rollout.status === 'halted' || rollout.status === 'running') && (
              <Button size="small" color="error" onClick={() => onAct(rollout, 'cancel')}>
                {t('autoUpdates.rollout.cancel', 'Cancel')}
              </Button>
            )}
          </Stack>
          {rollout.status === 'halted' && (
            <Alert severity="error" sx={{ mb: 1 }}>
              {t(
                'cleanupPolicies.haltedBecause',
                'Halted: {{reason}} ({{hosts}}). Nothing more is removed until someone resumes or cancels it.',
                { reason: haltLabel(t, rollout.halt_reason), hosts: culprits(rollout) },
              )}
            </Alert>
          )}
          {rollout.stages.map((stage, index) => (
            <Fleet key={`${rollout.id}-${index}`} stage={stage} report={rollout.mode === 'report'} />
          ))}
        </Box>
      ))}
    </Stack>
  );
};

export default CleanupRollouts;
