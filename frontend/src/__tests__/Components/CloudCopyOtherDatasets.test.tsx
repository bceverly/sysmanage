// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { fireEvent, render, screen } from "@testing-library/react";
import { vi, test, expect } from "vitest";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string, vars?: Record<string, unknown>) =>
      String(fallback ?? key).replace(/{{(\w+)}}/g, (_m, k) => String(vars?.[k] ?? "")),
  }),
}));

import CloudCopyOtherDatasets from "../../Components/Backups/CloudCopyOtherDatasets";

const listed = {
  reported_at: "2026-11-28T12:00:00",
  storage_dataset: "zfs-pool/backups/restate",
  datasets: [
    { name: "zfs-pool/backups/restate", used: 1, send_bytes: 1, mountpoint: "/srv/backups/restate", in_copy: true },
    { name: "zfs-pool/backups/restate/beast", used: 1, send_bytes: 1, mountpoint: "/x", in_copy: true },
    { name: "zfs-pool/legacy", used: 2e11, send_bytes: 2e11, mountpoint: "/zfs-pool/legacy", in_copy: false, monthly_usd: 0.2 },
    { name: "zfs-pool/gdr", used: 5e12, send_bytes: 5e12, mountpoint: "/zfs-pool/gdr", in_copy: false, monthly_usd: 4.95 },
  ],
};

test("lists what the copy does not take, biggest first, with a cost, and adds one", () => {
  const onAdd = vi.fn();
  render(<CloudCopyOtherDatasets listed={listed} include={[]} exclude={[]} onAdd={onAdd} />);
  const names = screen.getAllByText(/^zfs-pool\//).map((n) => n.textContent);
  expect(names).toEqual(["zfs-pool/gdr", "zfs-pool/legacy"]);
  expect(screen.getByText(/about \$4\.95 a month for each full copy/)).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: "Add" })[0]);
  expect(onAdd).toHaveBeenCalledWith("zfs-pool/gdr");
});

test("a dataset already added in the dialog is not offered again", () => {
  render(<CloudCopyOtherDatasets listed={listed} include={["zfs-pool/gdr"]} exclude={[]} onAdd={vi.fn()} />);
  expect(screen.queryByText("zfs-pool/gdr")).not.toBeInTheDocument();
});

test("before any report it says how to get one", () => {
  render(<CloudCopyOtherDatasets listed={null} include={[]} exclude={[]} onAdd={vi.fn()} />);
  expect(screen.getByText(/Check the bucket to list/)).toBeInTheDocument();
});
