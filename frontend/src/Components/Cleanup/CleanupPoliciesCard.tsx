// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Fleet cleanup policies (ROADMAP 27.8 S5, Pro+): scheduled cleanup of old
// kernels, unneeded packages and package caches per host group, inside each
// host's maintenance windows, fleet by fleet with the canary first; the
// policies' runs; and the fleet report of reclaimable space.  Without the
// licensed engine the server answers 402 and the card is not shown.

import React, { useCallback, useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CardHeader,
  Chip,
  Divider,
  IconButton,
  Stack,
  Tooltip,
  Typography,
} from '@mui/material';
import DeleteIcon from '@mui/icons-material/Delete';
import EditIcon from '@mui/icons-material/Edit';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useTranslation } from 'react-i18next';
import axiosInstance from '../../Services/api.js';
import {
  cleanupPoliciesService,
  type CleanupPolicy,
  type CleanupPolicyInput,
  type CleanupRollout,
  type FleetReport,
} from '../../Services/cleanupPolicies';
import { formatUTCTimestamp } from '../../utils/dateUtils';
import CleanupFleetReport from './CleanupFleetReport';
import CleanupPolicyDialog from './CleanupPolicyDialog';
import CleanupRollouts from './CleanupRollouts';
import { policyErrorLabel } from './cleanupLabels';

type Tag = { id: string; name: string };

const errorCode = (err: unknown): string | undefined =>
  (err as { response?: { data?: { detail?: { code?: string } } } })?.response?.data?.detail?.code;

const CleanupPoliciesCard: React.FC = () => {
  const { t } = useTranslation();
  const [policies, setPolicies] = useState<CleanupPolicy[] | null>(null);
  const [rollouts, setRollouts] = useState<CleanupRollout[]>([]);
  const [report, setReport] = useState<FleetReport | null>(null);
  const [tags, setTags] = useState<Tag[]>([]);
  const [editing, setEditing] = useState<CleanupPolicy | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setPolicies(await cleanupPoliciesService.list());
    } catch {
      setPolicies(null); // 402: not licensed -- the card stays hidden
      return;
    }
    const [rows, fleet, tagResp] = await Promise.allSettled([
      cleanupPoliciesService.rollouts(10),
      cleanupPoliciesService.report(),
      axiosInstance.get('/api/v1/tags'),
    ]);
    if (rows.status === 'fulfilled') setRollouts(rows.value);
    if (fleet.status === 'fulfilled') setReport(fleet.value);
    if (tagResp.status === 'fulfilled') setTags(tagResp.value.data || []);
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (policies === null) return null;

  const tagName = (id: string | null) =>
    id ? tags.find((tag) => tag.id === id)?.name ?? id : t('cleanupPolicies.allHosts', 'Every host');

  const save = async (body: CleanupPolicyInput) => {
    try {
      if (editing) await cleanupPoliciesService.update(editing.id, body);
      else await cleanupPoliciesService.create(body);
      setDialogOpen(false);
      setDialogError(null);
      await load();
    } catch (err) {
      setDialogError(policyErrorLabel(t, errorCode(err)));
    }
  };

  const act = async (action: () => Promise<unknown>) => {
    try {
      await action();
      setError(null);
      await load();
    } catch (err) {
      setError(policyErrorLabel(t, errorCode(err)));
    }
  };

  const remove = (policy: CleanupPolicy) => {
    if (globalThis.confirm(t('cleanupPolicies.confirmDelete', 'Delete the cleanup policy {{name}}?', { name: policy.name }))) {
      void act(() => cleanupPoliciesService.remove(policy.id));
    }
  };

  const onRollout = (rollout: CleanupRollout, action: 'resume' | 'cancel') => {
    const question =
      action === 'resume'
        ? t('autoUpdates.rollout.resumeReason', 'Why continue past this fleet?')
        : t('autoUpdates.rollout.cancelReason', 'Why cancel this rollout?');
    const reason = globalThis.prompt(question);
    if (!reason?.trim()) return;
    void act(() =>
      action === 'resume'
        ? cleanupPoliciesService.resume(rollout.id, reason.trim())
        : cleanupPoliciesService.cancel(rollout.id, reason.trim()),
    );
  };

  return (
    <Card>
      <CardHeader
        title={t('cleanupPolicies.title', 'Cleanup policies')}
        subheader={t(
          'cleanupPolicies.subtitle',
          'Old kernels, unneeded packages and package caches removed on a schedule, inside each host\'s maintenance window, fleet by fleet: each fleet cleans up and proves itself before the next.',
        )}
        action={
          <Button
            variant="outlined"
            size="small"
            onClick={() => {
              setEditing(null);
              setDialogError(null);
              setDialogOpen(true);
            }}
          >
            {t('cleanupPolicies.add', 'New policy')}
          </Button>
        }
      />
      <CardContent>
        {error && <Alert severity="error" sx={{ mb: 1 }}>{error}</Alert>}
        {policies.length === 0 && (
          <Typography variant="body2" sx={{ color: 'text.secondary' }}>
            {t('cleanupPolicies.empty', 'No cleanup policies yet.')}
          </Typography>
        )}
        <Stack spacing={1} divider={<Divider flexItem />}>
          {policies.map((policy) => (
            <Stack key={policy.id} direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
              <Typography variant="subtitle2">{policy.name}</Typography>
              <Chip size="small" label={tagName(policy.tag_id)} />
              <Chip
                size="small"
                variant="outlined"
                color={policy.mode === 'apply' ? 'primary' : 'default'}
                label={policy.mode === 'apply' ? t('cleanupPolicies.applies', 'Removes') : t('cleanupPolicies.reportOnly', 'Report only')}
              />
              {!policy.enabled && <Chip size="small" label={t('cleanupPolicies.disabled', 'Disabled')} />}
              <Typography variant="caption" sx={{ color: 'text.secondary' }}>
                {t('cleanupPolicies.summary', 'keeps {{n}} kernels; next run {{when}}', {
                  n: policy.keep_kernels,
                  when: formatUTCTimestamp(policy.next_run ?? '', '--'),
                })}
              </Typography>
              <Box sx={{ flexGrow: 1 }} />
              <Tooltip title={t('cleanupPolicies.runNow', 'Run now')}>
                <IconButton
                  size="small"
                  aria-label={t('cleanupPolicies.runNow', 'Run now')}
                  onClick={() => void act(() => cleanupPoliciesService.run(policy.id))}
                >
                  <PlayArrowIcon fontSize="small" />
                </IconButton>
              </Tooltip>
              <Tooltip title={t('common.edit', 'Edit')}>
                <IconButton
                  size="small"
                  aria-label={t('common.edit', 'Edit')}
                  onClick={() => {
                    setEditing(policy);
                    setDialogError(null);
                    setDialogOpen(true);
                  }}
                >
                  <EditIcon fontSize="small" />
                </IconButton>
              </Tooltip>
              <Tooltip title={t('common.delete', 'Delete')}>
                <IconButton size="small" aria-label={t('common.delete', 'Delete')} onClick={() => remove(policy)}>
                  <DeleteIcon fontSize="small" />
                </IconButton>
              </Tooltip>
            </Stack>
          ))}
        </Stack>
        {rollouts.length > 0 && (
          <Box sx={{ mt: 3 }}>
            <Typography variant="subtitle1" sx={{ mb: 1 }}>
              {t('cleanupPolicies.runs', 'Recent runs')}
            </Typography>
            <CleanupRollouts rollouts={rollouts} onAct={onRollout} />
          </Box>
        )}
        {report && (
          <Box sx={{ mt: 3 }}>
            <Typography variant="subtitle1" sx={{ mb: 1 }}>
              {t('cleanupPolicies.report.title', 'Reclaimable space')}
            </Typography>
            <CleanupFleetReport report={report} />
          </Box>
        )}
      </CardContent>
      <CleanupPolicyDialog
        open={dialogOpen}
        policy={editing}
        tags={tags}
        error={dialogError}
        onClose={() => setDialogOpen(false)}
        onSave={(body) => void save(body)}
      />
    </Card>
  );
};

export default CleanupPoliciesCard;
