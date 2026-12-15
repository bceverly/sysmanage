// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { vi, describe, beforeEach, afterEach, test, expect } from "vitest";

// One `t` per module, never per render -- see UserDetail.test.tsx.
vi.mock("react-i18next", () => {
  const t = (key: string, fallback?: string) =>
    typeof fallback === "string" ? fallback : key;
  return { useTranslation: () => ({ t, i18n: { language: "en" } }) };
});

vi.mock("../../Services/mfa", () => ({
  getMfaStatus: vi.fn(),
  enrollStart: vi.fn(),
  enrollComplete: vi.fn(),
  disableMfa: vi.fn(),
  regenerateBackupCodes: vi.fn(),
}));

import {
  getMfaStatus,
  enrollStart,
  enrollComplete,
  disableMfa,
  regenerateBackupCodes,
} from "../../Services/mfa";
import MfaEnrollmentCard, { groupSecret } from "../../Components/MfaEnrollmentCard";

const NOT_ENROLLED = {
  enrolled: false,
  remaining_backup_codes: 0,
  admin_required: false,
  grace_period_days: 0,
};
const ENROLLED = {
  enrolled: true,
  enrolled_at: "2026-08-01T00:00:00Z",
  last_used_at: "2026-08-10T00:00:00Z",
  last_used_method: "totp",
  remaining_backup_codes: 5,
  admin_required: false,
  grace_period_days: 0,
};
const ENROLL_START = {
  secret: "SECRET123",
  provisioning_uri: "otpauth://totp/SysManage:ana",
  issuer: "SysManage",
  account_name: "ana@invalid",
};

describe("MfaEnrollmentCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getMfaStatus).mockResolvedValue(NOT_ENROLLED);
    vi.mocked(enrollStart).mockResolvedValue(ENROLL_START);
    vi.mocked(enrollComplete).mockResolvedValue({
      backup_codes: ["aaa-111", "bbb-222"],
      enrolled_at: "2026-08-20T00:00:00Z",
    });
    vi.mocked(disableMfa).mockResolvedValue(undefined as never);
    vi.mocked(regenerateBackupCodes).mockResolvedValue({
      backup_codes: ["ccc-333"],
      enrolled_at: "2026-08-20T00:00:00Z",
    });
  });

  afterEach(() => vi.restoreAllMocks());

  test("offers enrollment when MFA is off", async () => {
    render(<MfaEnrollmentCard />);
    expect(
      await screen.findByText("Two-Factor Authentication"),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enable MFA" })).toBeInTheDocument();
  });

  test("shows the enabled panel when already enrolled", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
    render(<MfaEnrollmentCard />);
    expect(
      await screen.findByText("Two-Factor Authentication: Enabled"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Disable MFA" }),
    ).toBeInTheDocument();
  });

  test("reports a status load failure", async () => {
    vi.mocked(getMfaStatus).mockRejectedValue(new Error("down"));
    render(<MfaEnrollmentCard />);
    expect(
      await screen.findByText("Could not load MFA status."),
    ).toBeInTheDocument();
  });

  test("starting enrollment shows the setup step", async () => {
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    expect(
      await screen.findByText("Set up Two-Factor Authentication"),
    ).toBeInTheDocument();
    // A first enrollment asks for no password.
    expect(enrollStart).toHaveBeenCalledWith();
  });

  test("the setup step shows a QR code of the URI and the key to type instead", async () => {
    const { container } = render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    const qr = await screen.findByRole("img", { name: "QR code for your authenticator app" });
    expect(qr.tagName.toLowerCase()).toBe("svg");
    expect(container.querySelectorAll("svg path").length).toBeGreaterThan(0);
    // the URI is in the code, not printed for anyone to type
    expect(screen.queryByText("otpauth://totp/SysManage:ana")).not.toBeInTheDocument();
    expect(screen.getByText("SECR ET12 3")).toBeInTheDocument();
  });

  test("the key is shown in groups of four", () => {
    expect(groupSecret("JBSWY3DPEHPK3PXP")).toBe("JBSW Y3DP EHPK 3PXP");
    expect(groupSecret(" JBSW Y3DP ")).toBe("JBSW Y3DP");
    expect(groupSecret("")).toBe("");
  });

  test("reports a failure to start enrollment", async () => {
    vi.mocked(enrollStart).mockRejectedValue(new Error("nope"));
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    expect(
      await screen.findByText("Could not start enrollment."),
    ).toBeInTheDocument();
  });

  test("completing enrollment sends the trimmed code and reveals backup codes", async () => {
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    fireEvent.change(await screen.findByLabelText(/^Code from authenticator/), {
      target: { value: "  123456  " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify & Enroll" }));
    // Whitespace pasted from an authenticator app must not reach the server.
    await waitFor(() => expect(enrollComplete).toHaveBeenCalledWith("123456"));
    expect(
      await screen.findByText("Save your backup codes"),
    ).toBeInTheDocument();
    expect(screen.getByText("aaa-111")).toBeInTheDocument();
  });

  test("a rejected code is reported without leaving the step", async () => {
    vi.mocked(enrollComplete).mockRejectedValue(new Error("bad"));
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    fireEvent.change(await screen.findByLabelText(/^Code from authenticator/), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify & Enroll" }));
    expect(
      await screen.findByText("Invalid code -- please try again."),
    ).toBeInTheDocument();
  });

  test("the backup codes cannot be dismissed until acknowledged", async () => {
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable MFA" }));
    fireEvent.change(await screen.findByLabelText(/^Code from authenticator/), {
      target: { value: "123456" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Verify & Enroll" }));
    await screen.findByText("Save your backup codes");

    // Done stays disabled until the user confirms they saved the codes --
    // these are shown exactly once, so dismissing by accident loses them.
    const done = screen.getByRole("button", { name: "Done" });
    expect(done).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(done).not.toBeDisabled();
    fireEvent.click(done);
    await waitFor(() =>
      expect(screen.queryByText("Save your backup codes")).not.toBeInTheDocument(),
    );
  });

  test("disabling MFA sends the password and refreshes status", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Disable MFA" }));
    fireEvent.change(await screen.findByLabelText(/^Password/), {
      target: { value: "hunter2" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Disable" }));
    await waitFor(() => expect(disableMfa).toHaveBeenCalledWith("hunter2"));
    // A refresh proves the panel reflects the server, not local state.
    expect(getMfaStatus).toHaveBeenCalledTimes(2);
  });

  test("a wrong password when disabling is reported", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
    vi.mocked(disableMfa).mockRejectedValue(new Error("bad password"));
    render(<MfaEnrollmentCard />);
    fireEvent.click(await screen.findByRole("button", { name: "Disable MFA" }));
    fireEvent.change(await screen.findByLabelText(/^Password/), {
      target: { value: "wrong" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Disable" }));
    expect(
      await screen.findByText("Could not disable MFA -- check your password."),
    ).toBeInTheDocument();
  });

  test("regenerating backup codes sends the TOTP code and shows the new set", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
    render(<MfaEnrollmentCard />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Regenerate backup codes" }),
    );
    fireEvent.change(await screen.findByLabelText(/^Code from authenticator/), {
      target: { value: " 654321 " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Regenerate" }));
    await waitFor(() =>
      expect(regenerateBackupCodes).toHaveBeenCalledWith("654321"),
    );
    expect(await screen.findByText("ccc-333")).toBeInTheDocument();
  });

  test("a rejected regeneration is reported", async () => {
    vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
    vi.mocked(regenerateBackupCodes).mockRejectedValue(new Error("bad"));
    render(<MfaEnrollmentCard />);
    fireEvent.click(
      await screen.findByRole("button", { name: "Regenerate backup codes" }),
    );
    fireEvent.change(await screen.findByLabelText(/^Code from authenticator/), {
      target: { value: "000000" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Regenerate" }));
    expect(
      await screen.findByText(
        "Could not regenerate codes -- check your TOTP code.",
      ),
    ).toBeInTheDocument();
  });

  describe("setting up a new authenticator", () => {
    const openDialog = async () => {
      vi.mocked(getMfaStatus).mockResolvedValue(ENROLLED);
      render(<MfaEnrollmentCard />);
      fireEvent.click(
        await screen.findByRole("button", { name: "Set up a new authenticator" }),
      );
      return screen.findByLabelText(/^Password/);
    };

    test("cannot continue without the password", async () => {
      await openDialog();
      expect(screen.getByText("Set up a new authenticator?")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
      expect(enrollStart).not.toHaveBeenCalled();
    });

    test("a wrong password is reported and the old setup stays", async () => {
      vi.mocked(enrollStart).mockRejectedValue(new Error("401"));
      fireEvent.change(await openDialog(), { target: { value: "wrong" } });
      fireEvent.click(screen.getByRole("button", { name: "Continue" }));
      await waitFor(() => expect(enrollStart).toHaveBeenCalledWith("wrong"));
      expect(
        await screen.findByText("Could not start setup -- check your password."),
      ).toBeInTheDocument();
      expect(
        screen.queryByText("Set up Two-Factor Authentication"),
      ).not.toBeInTheDocument();
    });

    test("the right password starts setup and confirms with it", async () => {
      fireEvent.change(await openDialog(), { target: { value: "hunter2" } });
      fireEvent.click(screen.getByRole("button", { name: "Continue" }));
      await waitFor(() => expect(enrollStart).toHaveBeenCalledWith("hunter2"));
      expect(
        await screen.findByText("Set up Two-Factor Authentication"),
      ).toBeInTheDocument();
      fireEvent.change(screen.getByLabelText(/^Code from authenticator/), {
        target: { value: " 123456 " },
      });
      fireEvent.click(screen.getByRole("button", { name: "Verify & Enroll" }));
      await waitFor(() =>
        expect(enrollComplete).toHaveBeenCalledWith("123456", "hunter2"),
      );
      expect(await screen.findByText("Save your backup codes")).toBeInTheDocument();
    });

    test("cancelling forgets the password", async () => {
      fireEvent.change(await openDialog(), { target: { value: "hunter2" } });
      fireEvent.click(screen.getByRole("button", { name: "Continue" }));
      await screen.findByText("Set up Two-Factor Authentication");
      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      fireEvent.click(
        await screen.findByRole("button", { name: "Set up a new authenticator" }),
      );
      expect(await screen.findByLabelText(/^Password/)).toHaveValue("");
    });
  });
});
