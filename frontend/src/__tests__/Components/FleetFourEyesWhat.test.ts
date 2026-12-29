// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// How a held configuration profile assignment schedule reads in the
// approvals list (28.5, 2026-12-21): its runs are approved once, when the
// schedule is made or changed.

import { test, expect } from "vitest";
import type { TFunction } from "i18next";

import { fleetWhat } from "../../Components/Backups/FleetFourEyesSetting";
import type { RestoreRequest } from "../../Services/backupFourEyes";

const t = ((key: string, text: string, values: Record<string, unknown>) =>
  `${key}|${text.replace(/\{\{(\w+)\}\}/g, (_m, name) => String(values[name]))}`) as unknown as TFunction;

const held = (over: Partial<RestoreRequest>): RestoreRequest =>
  (({
    id: "r1",
    kind: "sched_cfg_assign",
    name: "web baseline",
    hosts: 12,
    ...over
  }) as RestoreRequest);

test("a held assignment schedule names the profile and its hosts", () => {
  expect(fleetWhat(t, held({}))).toBe(
    "backups.approvals.schedCfgAssignWhat|Approve the schedule of configuration profile web baseline (12 hosts)",
  );
});

test("a job template schedule still reads as one", () => {
  expect(fleetWhat(t, held({ kind: "sched_cfg_job" }))).toContain("schedCfgJobWhat");
});

test("approving hosts is no longer a held kind: an old request reads as a command", () => {
  // Bulk host approval is never held since 2026-12-21; a host_approve
  // request still pending from before falls back to the generic text.
  expect(fleetWhat(t, held({ kind: "host_approve", name: null, hosts: 7 }))).toBe(
    "backups.approvals.fleetOtherWhat|A command to 7 hosts",
  );
});
