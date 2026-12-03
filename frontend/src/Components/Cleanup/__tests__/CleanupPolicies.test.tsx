// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Fleet cleanup policies (ROADMAP 27.8 S5): the card is hidden without the
// licensed engine, lists policies with their host group and mode, explains a
// refused setting, shows why a run halted, and totals reclaimable space.

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, test, vi } from 'vitest';

vi.mock('react-i18next', () => {
  const t = (key: string, fallback?: string, opts?: Record<string, unknown>) => {
    let s = typeof fallback === 'string' ? fallback : key;
    for (const [k, v] of Object.entries(opts ?? {})) {
      s = s.replace(new RegExp(`{{${k}}}`, 'g'), String(v));
    }
    return s;
  };
  return { useTranslation: () => ({ t, i18n: { language: 'en' } }) };
});

vi.mock('../../../Services/api.js', () => ({
  default: { get: vi.fn(async () => ({ data: [{ id: 't1', name: 'web' }] })) },
}));

vi.mock('../../../Services/cleanupPolicies', () => ({
  cleanupPoliciesService: {
    list: vi.fn(), create: vi.fn(), update: vi.fn(), remove: vi.fn(), run: vi.fn(),
    rollouts: vi.fn(), resume: vi.fn(), cancel: vi.fn(), report: vi.fn(),
  },
}));

import { cleanupPoliciesService } from '../../../Services/cleanupPolicies';
import CleanupPoliciesCard from '../CleanupPoliciesCard';

const svc = cleanupPoliciesService as unknown as Record<string, ReturnType<typeof vi.fn>>;

const POLICY = {
  id: 'p1', name: 'Weekly hygiene', enabled: true, tag_id: 't1', cron: '0 3 * * 0',
  mode: 'apply', keep_kernels: 3, remove_orphans: true, clean_caches: false,
  never_remove: ['zfs*'], rollout_enabled: false, rollout_max_failure_pct: 0,
  rollout_stages: [], next_run: '2026-12-06T03:00:00', last_run: null,
};

const REPORT = {
  hosts: [{ host_id: 'a', hostname: 'a.lab', as_of: '2026-12-01T10:00:00', packages: 3,
            old_kernels: 1, orphans: 1, package_bytes: 2048, cache_bytes: 1024,
            total_bytes: 3072, measured: true }],
  total_bytes: 3072, package_bytes: 2048, cache_bytes: 1024, old_kernels: 1,
  orphans: 1, hosts_measured: 1, hosts_unmeasured: 0,
};

const HALTED = {
  id: 'r1', policy_id: 'p1', policy_name: 'Weekly hygiene', mode: 'apply', status: 'halted',
  stage_index: 0, started_at: '2026-12-01T03:00:00', completed_at: null,
  halt_reason: 'boot_path_broken', halt_detail: { culprits: ['a'] }, ended_by: null,
  end_reason: null,
  stages: [{ name: 'Canary', status: 'halted', host_ids: ['a'],
             counts: { cleaned: 0, failed: 1, in_flight: 0, proving: 0, other: 0 },
             hosts: [{ host_id: 'a', hostname: 'a.lab', plan_status: 'planned',
                       plan_error: null, reclaimable_bytes: 2048, cache_bytes: null,
                       planned: 2, approved: 2, held: [], apply_status: 'boot_path_broken',
                       apply_error: null, removed: 2, cache_status: null }] }],
};

beforeEach(() => {
  vi.clearAllMocks();
  svc.list.mockResolvedValue([POLICY]);
  svc.rollouts.mockResolvedValue([]);
  svc.report.mockResolvedValue(REPORT);
});

describe('CleanupPoliciesCard', () => {
  test('is hidden without the licensed engine', async () => {
    svc.list.mockRejectedValue({ response: { status: 402 } });
    const { container } = render(<CleanupPoliciesCard />);
    await waitFor(() => expect(svc.list).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  test('lists policies and totals reclaimable space', async () => {
    render(<CleanupPoliciesCard />);
    expect(await screen.findByText('Weekly hygiene')).toBeInTheDocument();
    expect(await screen.findByText('web')).toBeInTheDocument();
    expect(screen.getByText('Removes')).toBeInTheDocument();
    expect(await screen.findByText(/Reclaimable across the fleet: 3.0 KB/)).toBeInTheDocument();
    expect(screen.getByText('a.lab')).toBeInTheDocument();
  });

  test('a refused setting is explained from its code', async () => {
    svc.create.mockRejectedValue({ response: { data: { detail: { code: 'invalid_never_remove' } } } });
    render(<CleanupPoliciesCard />);
    fireEvent.click(await screen.findByText('New policy'));
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: 'Bad' } });
    fireEvent.click(screen.getByText('Save'));
    expect(await screen.findByText(/not starting with a dash/)).toBeInTheDocument();
    expect(svc.create.mock.calls[0][0]).toMatchObject({ name: 'Bad', mode: 'apply', keep_kernels: 2 });
  });

  test('a halted run says why and resumes only with a reason', async () => {
    svc.rollouts.mockResolvedValue([HALTED]);
    svc.resume.mockResolvedValue(HALTED);
    const prompt = vi.spyOn(globalThis, 'prompt').mockReturnValue('checked the host');
    render(<CleanupPoliciesCard />);
    expect(await screen.findByText(/could not find the boot files/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Resume'));
    await waitFor(() => expect(svc.resume).toHaveBeenCalledWith('r1', 'checked the host'));
    prompt.mockRestore();
  });

  test('run now starts the policy', async () => {
    svc.run.mockResolvedValue(HALTED);
    render(<CleanupPoliciesCard />);
    fireEvent.click(await screen.findByLabelText('Run now'));
    await waitFor(() => expect(svc.run).toHaveBeenCalledWith('p1'));
  });
});

// 2026-12-03: a fleet where no host cleaned up halts (it proved nothing).
describe('haltLabel', () => {
  test('names a fleet that cleaned up nothing', async () => {
    const { haltLabel } = await import('../cleanupLabels');
    const t = ((_k: string, fallback: string) => fallback) as unknown as Parameters<typeof haltLabel>[0];
    expect(haltLabel(t, 'nothing_cleaned')).toMatch(/no host in this fleet cleaned up/);
    expect(haltLabel(t, 'something_new')).toBe('something_new');
  });
});
