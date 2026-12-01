// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// t14 (LUKS), 2026-12-01: rebooted from the UI, it waited at its passphrase
// prompt until someone reached the console.  Reboots now say so first.

import { fireEvent, render, screen } from "@testing-library/react";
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

import BootUnlockNotice from "../../Components/BootUnlockNotice";
import BulkRebootDialog from "../../Components/BulkRebootDialog";

const T14 = { id: "1", fqdn: "t14", boot_unlock_required: true, boot_unlock_method: "luks" };
const T480 = { id: "2", fqdn: "t480", boot_unlock_required: false };

test("a LUKS host's reboot names its passphrase prompt", () => {
  render(<BootUnlockNotice hosts={[T14]} />);
  expect(screen.getByText(/t14 asks for its LUKS passphrase when it starts/)).toBeInTheDocument();
});

test("nothing for hosts that boot unattended or have not said", () => {
  const { container } = render(<BootUnlockNotice hosts={[T480, { id: "3", fqdn: "old" }]} />);
  expect(container).toBeEmptyDOMElement();
});

test("Reboot Selected asks first and lists the hosts that will wait", () => {
  const onConfirm = vi.fn();
  render(<BulkRebootDialog open hosts={[T14, T480]} onCancel={vi.fn()} onConfirm={onConfirm} />);
  expect(screen.getByText(/Reboot 2 host\(s\)\?/)).toBeInTheDocument();
  expect(screen.getByText(/t14: LUKS passphrase/)).toBeInTheDocument();
  expect(onConfirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("Reboot Anyway"));
  expect(onConfirm).toHaveBeenCalledTimes(1);
});
