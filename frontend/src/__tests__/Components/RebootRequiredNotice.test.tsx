// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// t14, 2026-12-01: "Reboot required" with no reason, and no word on whether
// Livepatch let it wait.

import { render, screen } from "@testing-library/react";
import { vi, test, expect } from "vitest";

vi.mock("react-i18next", () => {
  const fill = (text: string, opts?: Record<string, unknown>) =>
    text.replace(/\{\{(\w+)\}\}/g, (_m, key) => String(opts?.[key] ?? ""));
  const value = {
    t: (k: string, f?: string | Record<string, unknown>, o?: Record<string, unknown>) =>
      typeof f === "string" ? fill(f, o) : k,
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

import RebootRequiredNotice from "../../Components/RebootRequiredNotice";

const REASON = "Kernel 7.0.0-44-generic is installed; 7.0.0-30-generic is running";

test("the reason the agent gave is shown", () => {
  render(<RebootRequiredNotice host={{ reboot_required: true, reboot_required_reason: REASON }} />);
  expect(screen.getByText(REASON)).toBeInTheDocument();
});

test("Livepatch keeping the kernel patched lets the reboot wait", () => {
  render(<RebootRequiredNotice host={{ reboot_required: true, livepatch: { patch_state: "applied" } }} />);
  expect(screen.getByText(/can wait for its maintenance window/)).toBeInTheDocument();
  expect(screen.getByTestId("reboot-required-notice").className).toMatch(/Info/);
});

test("Livepatch that has not patched it says reboot soon", () => {
  render(<RebootRequiredNotice host={{ reboot_required: true, livepatch: { patch_state: "kernel-upgrade-required" } }} />);
  expect(screen.getByText(/has not patched the running kernel \(kernel-upgrade-required\)/)).toBeInTheDocument();
});

test("nothing when no reboot is needed", () => {
  const { container } = render(<RebootRequiredNotice host={{ reboot_required: false, reboot_required_reason: REASON }} />);
  expect(container).toBeEmptyDOMElement();
});
