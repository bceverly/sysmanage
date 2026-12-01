// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// An update sent to its host and not yet answered.  The agent runs the
// server's commands one at a time, so an update can wait behind a long
// malware scan; t14's waited most of an hour and looked as if it had not
// taken (2026-11-30).  The pill says so, and on hover says what it waits on.

import React from 'react';
import { Tooltip } from '@mui/material';
import { useTranslation } from 'react-i18next';
import type { UpdateWaiting } from '../Services/updates';

type T = (key: string, fallback: string) => string;

// Friendly names for what an agent is commonly busy with.
const taskName = (t: T, command: string): string => {
  const names: Record<string, string> = {
    run_malware_scan: t('updates.waiting.task.malwareScan', 'a malware scan'),
    backup_run: t('updates.waiting.task.backup', 'a backup'),
    backup_configure: t('updates.waiting.task.backupConfigure', 'a backup configuration'),
    collect_available_packages: t('updates.waiting.task.packages', 'a package inventory'),
    apply_deployment_plan: t('updates.waiting.task.deployment', 'a software deployment'),
    run_query_pack: t('updates.waiting.task.queryPack', 'a query pack'),
  };
  return names[command] ?? t('updates.waiting.task.other', 'another task');
};

const INSTALLING = 'apply_updates';

const UpdateWaitingPill: React.FC<{ waiting: UpdateWaiting }> = ({ waiting }) => {
  const { t, i18n } = useTranslation();
  const running = waiting.running;
  if (running && running.command_type === INSTALLING) {
    return (
      <Tooltip title={t('updates.waiting.installingHint', 'This host is installing updates now.')}>
        <span className="updates__status-pill pending" data-testid="update-waiting-pill">
          {t('updates.waiting.installing', 'Installing')}
        </span>
      </Tooltip>
    );
  }
  let hint: string;
  if (running) {
    const task = taskName(t as T, running.command_type);
    const since = running.started_at
      ? new Date(running.started_at).toLocaleTimeString(i18n.language, {
        hour: 'numeric', minute: '2-digit',
      })
      : '';
    hint = since
      ? t('updates.waiting.behindSince', {
        defaultValue: 'Waiting for {{task}} (running since {{time}}) to finish on this host.',
        task, time: since,
      })
      : t('updates.waiting.behind', {
        defaultValue: 'Waiting for {{task}} to finish on this host.', task,
      });
  } else if (waiting.reported) {
    hint = t('updates.waiting.queued', 'Queued for this host; its agent will start it next.');
  } else {
    hint = t('updates.waiting.unknown', 'Sent to this host; its agent has not said what it is doing.');
  }
  return (
    <Tooltip title={hint}>
      <span className="updates__status-pill pending" data-testid="update-waiting-pill">
        {t('updates.waiting.label', 'Waiting')}
      </span>
    </Tooltip>
  );
};

export default UpdateWaitingPill;
