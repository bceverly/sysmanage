// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// The host card's "Encrypted" chip names the kind of key new backups are
// sealed to: post-quantum (ML-KEM-1024 + X448) or OpenPGP (RSA).

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { vi, test, expect } from "vitest";

vi.mock("react-i18next", () => {
  const value = {
    t: (k: string, f?: string) => (typeof f === "string" ? f : k),
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

import EncryptedChip from "../../Components/Backups/EncryptedChip";

test("a post-quantum key says so", async () => {
  render(<EncryptedChip kind="post-quantum" />);
  const chip = screen.getByTestId("backup-encrypted-chip");
  expect(chip).toHaveTextContent("Encrypted, post-quantum");
  fireEvent.mouseOver(chip);
  await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("ML-KEM-1024 + X448"));
});

test("an OpenPGP key says how it moves to a post-quantum one", async () => {
  render(<EncryptedChip kind="openpgp" />);
  const chip = screen.getByTestId("backup-encrypted-chip");
  expect(chip).toHaveTextContent("Encrypted");
  fireEvent.mouseOver(chip);
  await waitFor(() => expect(screen.getByRole("tooltip")).toHaveTextContent("restate 5.1"));
});

test("an unknown kind is plainly encrypted", () => {
  render(<EncryptedChip kind={null} />);
  expect(screen.getByTestId("backup-encrypted-chip")).toHaveTextContent(/^Encrypted$/);
  expect(screen.queryByRole("tooltip")).toBeNull();
});
