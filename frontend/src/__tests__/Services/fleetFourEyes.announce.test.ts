// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes (28.5): the API client says so when the server held a per-host
// command (the rate-based hold) or a saved schedule waits for approval.

import { describe, expect, test, vi } from 'vitest';
import { announceRateHeld, announceScheduleHeld } from '../../Services/fleetFourEyes';

const held = { status: 'awaiting_approval' as const, request_id: 'r', kind: 'host_command', hosts: 7 };

describe('four-eyes announcements', () => {
  test('a rate-held command says how many hosts and that it waits', () => {
    const alert = vi.spyOn(globalThis, 'alert').mockImplementation(() => {});
    announceRateHeld(held);
    expect(alert.mock.calls[0][0]).toMatch(/7 hosts one at a time/);
    alert.mockRestore();
  });

  test('a request aimed at many hosts at once says so', () => {
    const alert = vi.spyOn(globalThis, 'alert').mockImplementation(() => {});
    announceRateHeld({ ...held, whole: true });
    expect(alert.mock.calls[0][0]).toMatch(/aimed at 7 hosts/);
    alert.mockRestore();
  });

  test('a held schedule says its runs wait', () => {
    const alert = vi.spyOn(globalThis, 'alert').mockImplementation(() => {});
    announceScheduleHeld({ ...held, kind: 'sched_cfg_job' });
    expect(alert.mock.calls[0][0]).toMatch(/runs on 7 hosts/);
    alert.mockRestore();
  });
});
