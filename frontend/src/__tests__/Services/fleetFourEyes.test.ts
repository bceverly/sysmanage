// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Four-eyes for fleet-wide commands: telling a held answer from a result.

import { expect, test } from "vitest";
import type { TFunction } from "i18next";

import { heldText, isHeld } from "../../Services/fleetFourEyes";

const t = ((_k: string, text: string, opts?: { count: number }) =>
  text.replace("{{count}}", String(opts?.count))) as unknown as TFunction;

test("only an awaiting_approval answer is held", () => {
  expect(isHeld({ status: "awaiting_approval", request_id: "r", kind: "update_run", hosts: 12 })).toBe(true);
  expect(isHeld({ results: [] })).toBe(false);
  expect(isHeld({ status: "broadcast" })).toBe(false);
  expect(isHeld(null)).toBe(false);
  expect(isHeld(undefined)).toBe(false);
  expect(isHeld("awaiting_approval")).toBe(false);
});

test("the notice names how many hosts", () => {
  expect(heldText(t, { status: "awaiting_approval", request_id: "r", kind: "update_run", hosts: 12 }))
    .toContain("aimed at 12 hosts");
});

test("a site that never reported its count is not called 0 hosts", () => {
  const text = heldText(t, { status: "awaiting_approval", request_id: "r", kind: "host_command", hosts: null });
  expect(text).toContain("has not yet reported how many hosts");
  expect(text).not.toContain("0 hosts");
});
