// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Words for fleet cleanup policies (ROADMAP 27.8 S5): the server sends codes.

import type { TFunction } from 'i18next';

/** Why a policy's settings were refused (422 ``{code}``). */
export function policyErrorLabel(t: TFunction, code: string | undefined): string {
  const labels: Record<string, string> = {
    name_required: t('cleanupPolicies.error.nameRequired', 'Give the policy a name.'),
    invalid_mode: t('cleanupPolicies.error.mode', 'Choose apply or report only.'),
    invalid_keep_kernels: t('cleanupPolicies.error.keepKernels', 'Keep between 2 and 10 kernels.'),
    invalid_never_remove: t(
      'cleanupPolicies.error.neverRemove',
      'Each never-remove entry is a package name or a pattern with * and ?, with no spaces, not starting with a dash.',
    ),
    too_many_never_remove: t('cleanupPolicies.error.tooManyNeverRemove', 'At most 200 never-remove entries.'),
    invalid_cron: t('cleanupPolicies.error.cron', 'The schedule is not a valid cron expression.'),
    stage_without_tag: t('cleanupPolicies.error.stageTag', 'Choose a tag for every fleet.'),
    invalid_soak: t('cleanupPolicies.error.soak', 'A soak time is at most 30 days.'),
    too_many_stages: t('cleanupPolicies.error.tooManyStages', 'At most 20 fleets.'),
    invalid_failure_pct: t('cleanupPolicies.error.failurePct', 'The failure share is between 0 and 100.'),
    unknown_tag: t('cleanupPolicies.error.unknownTag', 'That tag no longer exists.'),
    rollout_open: t(
      'cleanupPolicies.error.rolloutOpen',
      'This policy is already running; it starts again once its current run ends.',
    ),
  };
  return (code && labels[code]) || t('cleanupPolicies.error.save', 'Could not save the change');
}

export function haltLabel(t: TFunction, reason: string | null): string {
  const labels: Record<string, string> = {
    boot_path_broken: t(
      'cleanupPolicies.halt.bootPath',
      'a host could not find the boot files of a kernel it keeps after the cleanup',
    ),
    not_reporting: t('cleanupPolicies.halt.notReporting', 'a host stopped reporting after its cleanup'),
    cleanup_failures: t('cleanupPolicies.halt.failures', 'too many cleanups in this fleet failed'),
    nothing_cleaned: t(
      'cleanupPolicies.halt.nothingCleaned',
      'no host in this fleet cleaned up (every plan was refused or not supported), so it proved nothing',
    ),
  };
  return (reason && labels[reason]) || reason || '';
}

/** One host's step in a fleet: its plan, then its apply. */
export function hostStepLabel(t: TFunction, plan: string | null, apply: string | null): string {
  const labels: Record<string, string> = {
    queued: t('cleanupPolicies.step.queued', 'Waiting for the host'),
    planned: t('cleanupPolicies.step.planned', 'Planned'),
    done: t('cleanupPolicies.step.done', 'Cleaned up'),
    refused: t('cleanupPolicies.step.refused', 'Refused'),
    failed: t('cleanupPolicies.step.failed', 'Failed'),
    unsupported: t('cleanupPolicies.step.unsupported', 'Not supported on this host'),
    boot_path_broken: t('cleanupPolicies.step.bootPathBroken', 'Boot files missing'),
  };
  if (apply) {
    return apply === 'queued'
      ? t('cleanupPolicies.step.applyQueued', 'Waiting for its maintenance window')
      : labels[apply] ?? apply;
  }
  if (!plan) return t('cleanupPolicies.step.notStarted', 'Not started');
  return labels[plan] ?? plan;
}

/** Why a host's cleanup was refused (the server's codes). */
export function refusalLabel(t: TFunction, code: string | null): string {
  const labels: Record<string, string> = {
    running_kernel_not_proven: t(
      'cleanupPolicies.refusal.notProven',
      'its running kernel has not proven itself yet (it booted less than 15 minutes ago)',
    ),
    unknown_running_kernel: t('cleanupPolicies.refusal.unknownKernel', 'its running kernel is not known yet'),
    agent_cannot_clean_up: t('cleanupPolicies.refusal.agent', 'its agent cannot clean up'),
    no_answer: t('cleanupPolicies.refusal.noAnswer', 'the host did not answer within a day'),
  };
  return (code && labels[code]) || code || '';
}
