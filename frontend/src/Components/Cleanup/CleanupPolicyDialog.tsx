// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Create or change a fleet cleanup policy (ROADMAP 27.8 S5, Pro+): which
// hosts, when, what it may remove, report only or apply, and the fleets it
// rolls out through (the same fleet editor as automatic updates).

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Button,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import RolloutFields from '../AutoUpdates/RolloutFields';
import { newStageUid, stagesToSend } from '../AutoUpdates/RolloutFields';
import type { CleanupPolicy, CleanupPolicyInput } from '../../Services/cleanupPolicies';

export const ALL_HOSTS = '__all__';

export const emptyPolicy = (): CleanupPolicyInput => ({
  name: '',
  enabled: true,
  tag_id: null,
  cron: '0 3 * * 0',
  mode: 'apply',
  keep_kernels: 2,
  remove_orphans: true,
  clean_caches: false,
  never_remove: [],
  rollout_enabled: false,
  rollout_max_failure_pct: 0,
  rollout_stages: [],
});

interface Props {
  open: boolean;
  policy: CleanupPolicy | null;
  tags: { id: string; name: string }[];
  error: string | null;
  onClose: () => void;
  onSave: (body: CleanupPolicyInput) => void;
}

const CleanupPolicyDialog: React.FC<Props> = ({ open, policy, tags, error, onClose, onSave }) => {
  const { t } = useTranslation();
  const [form, setForm] = useState<CleanupPolicyInput>(emptyPolicy());
  const [neverText, setNeverText] = useState('');

  useEffect(() => {
    if (!open) return;
    const start = policy
      ? {
          ...policy,
          rollout_stages: policy.rollout_stages.map((s) => ({ ...s, uid: newStageUid() })),
        }
      : emptyPolicy();
    setForm(start);
    setNeverText((start.never_remove ?? []).join('\n'));
  }, [open, policy]);

  const save = () =>
    onSave({
      ...form,
      name: form.name.trim(),
      never_remove: neverText
        .split(/[\n,]/)
        .map((s) => s.trim())
        .filter(Boolean),
      rollout_stages: stagesToSend(form.rollout_enabled, form.rollout_stages),
    });

  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        {policy
          ? t('cleanupPolicies.editTitle', 'Change cleanup policy')
          : t('cleanupPolicies.newTitle', 'New cleanup policy')}
      </DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {error && <Alert severity="error">{error}</Alert>}
          <TextField
            label={t('cleanupPolicies.name', 'Name')}
            value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })}
            slotProps={{ htmlInput: { maxLength: 120 } }}
            required
          />
          <FormControl>
            <InputLabel id="cleanup-policy-hosts">{t('cleanupPolicies.hosts', 'Hosts')}</InputLabel>
            <Select
              labelId="cleanup-policy-hosts"
              label={t('cleanupPolicies.hosts', 'Hosts')}
              value={form.tag_id ?? ALL_HOSTS}
              onChange={(e) => setForm({ ...form, tag_id: e.target.value === ALL_HOSTS ? null : e.target.value })}
            >
              <MenuItem value={ALL_HOSTS}>{t('cleanupPolicies.allHosts', 'Every host')}</MenuItem>
              {tags.map((tag) => (
                <MenuItem key={tag.id} value={tag.id}>
                  {t('cleanupPolicies.taggedHosts', 'Hosts tagged {{tag}}', { tag: tag.name })}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <TextField
            label={t('cleanupPolicies.schedule', 'Schedule (cron, UTC)')}
            value={form.cron}
            onChange={(e) => setForm({ ...form, cron: e.target.value })}
            helperText={t(
              'cleanupPolicies.scheduleHelp',
              'When the policy starts. Removals still wait for each host\'s maintenance window.',
            )}
            slotProps={{ htmlInput: { maxLength: 100 } }}
          />
          <FormControl>
            <InputLabel id="cleanup-policy-mode">{t('cleanupPolicies.mode', 'What it does')}</InputLabel>
            <Select
              labelId="cleanup-policy-mode"
              label={t('cleanupPolicies.mode', 'What it does')}
              value={form.mode}
              onChange={(e) => setForm({ ...form, mode: e.target.value as 'apply' | 'report' })}
            >
              <MenuItem value="apply">{t('cleanupPolicies.modeApply', 'Remove what the plan lists')}</MenuItem>
              <MenuItem value="report">{t('cleanupPolicies.modeReport', 'Report only: plan, remove nothing')}</MenuItem>
            </Select>
          </FormControl>
          <TextField
            type="number"
            label={t('cleanupPolicies.keepKernels', 'Kernels to keep (at least)')}
            value={form.keep_kernels}
            onChange={(e) => setForm({ ...form, keep_kernels: Number.parseInt(e.target.value, 10) || 2 })}
            helperText={t(
              'cleanupPolicies.keepKernelsHelp',
              'Never fewer than the protections: the running kernel, the newest installed one and the last one proven by a boot are always kept.',
            )}
            slotProps={{ htmlInput: { min: 2, max: 10 } }}
          />
          <FormControlLabel
            control={
              <Checkbox
                checked={form.remove_orphans}
                onChange={(e) => setForm({ ...form, remove_orphans: e.target.checked })}
              />
            }
            label={t('cleanupPolicies.orphans', 'Remove unneeded packages (orphans)')}
          />
          <FormControlLabel
            control={
              <Checkbox
                checked={form.clean_caches}
                onChange={(e) => setForm({ ...form, clean_caches: e.target.checked })}
              />
            }
            label={t('cleanupPolicies.caches', 'Clean the package caches')}
          />
          <Typography variant="caption" color="text.secondary">
            {t(
              'cleanupPolicies.cachesHelp',
              'Never in the same run as a kernel removal: the removed kernel stays in the cache until the next run.',
            )}
          </Typography>
          <TextField
            multiline
            minRows={3}
            label={t('cleanupPolicies.neverRemove', 'Never remove (one package or pattern per line)')}
            value={neverText}
            onChange={(e) => setNeverText(e.target.value)}
            helperText={t(
              'cleanupPolicies.neverRemoveHelp',
              'For example linux-tools-* or zfs*. Kept on top of what the agent itself always keeps.',
            )}
          />
          <RolloutFields form={form} setForm={setForm} tags={tags} />
          <FormControlLabel
            control={
              <Checkbox checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
            }
            label={t('cleanupPolicies.enabled', 'Enabled')}
          />
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{t('common.cancel', 'Cancel')}</Button>
        <Button variant="contained" onClick={save} disabled={!form.name.trim()}>
          {t('common.save', 'Save')}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default CleanupPolicyDialog;
