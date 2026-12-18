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

const mockNavigate = vi.fn();
let mockSearch = "";
let mockHash = "#token=good-token";
vi.mock("react-router", () => ({
  useNavigate: () => mockNavigate,
  useLocation: () => ({ search: mockSearch, hash: mockHash }),
}));

vi.mock("../../Components/LanguageSelector", () => ({
  default: () => <div data-testid="lang" />,
}));

vi.mock("../../Services/api", () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));

import axiosInstance from "../../Services/api";
import ResetPassword from "../../Pages/ResetPassword";

const VALIDATE = "/api/v1/validate-reset-token";
const RESET = "/api/v1/reset-password";

const resetCalls = () =>
  vi.mocked(axiosInstance.post).mock.calls.filter(([url]) => url === RESET);

// The validation and the reset are both POSTs: refuse only one of them.
const refuse = (which: string, rejection: unknown) => {
  vi.mocked(axiosInstance.post).mockImplementation((url: string) =>
    url === which ? Promise.reject(rejection) : Promise.resolve({ data: {} }),
  );
};

const fillPasswords = (pw: string, confirm: string) => {
  fireEvent.change(screen.getByLabelText(/^New Password/), {
    target: { value: pw },
  });
  fireEvent.change(screen.getByLabelText(/^Confirm New Password/), {
    target: { value: confirm },
  });
};

describe("ResetPassword", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockSearch = "";
    mockHash = "#token=good-token";
    vi.mocked(axiosInstance.get).mockResolvedValue({ data: {} });
    vi.mocked(axiosInstance.post).mockResolvedValue({ data: {} });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  test("validates the token from the fragment, in the body, on mount", async () => {
    render(<ResetPassword />);
    expect(await screen.findByText("Reset Your Password")).toBeInTheDocument();
    expect(axiosInstance.post).toHaveBeenCalledWith(VALIDATE, {
      token: "good-token",
    });
    expect(axiosInstance.get).not.toHaveBeenCalled();
  });

  test("a link mailed before the fragment change (?token=) still works", async () => {
    mockHash = "";
    mockSearch = "?token=old-link";
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    expect(axiosInstance.post).toHaveBeenCalledWith(VALIDATE, {
      token: "old-link",
    });
  });

  test("a missing token short-circuits without calling the server", async () => {
    mockHash = "";
    render(<ResetPassword />);
    expect(
      await screen.findByText("No reset token provided"),
    ).toBeInTheDocument();
    expect(axiosInstance.post).not.toHaveBeenCalled();
  });

  test("the token never goes in a request URL", async () => {
    mockHash = "#token=" + encodeURIComponent("../../admin/x");
    render(<ResetPassword />);
    await waitFor(() => expect(axiosInstance.post).toHaveBeenCalled());
    expect(axiosInstance.post).toHaveBeenCalledWith(VALIDATE, {
      token: "../../admin/x",
    });
  });

  test("an invalid token renders the failure panel", async () => {
    refuse(VALIDATE, {
      response: { data: { detail: "token expired" } },
    });
    render(<ResetPassword />);
    expect(await screen.findByText("Invalid Reset Link")).toBeInTheDocument();
    expect(screen.getByText("token expired")).toBeInTheDocument();
  });

  test("falls back to a generic message when the rejection has no detail", async () => {
    refuse(VALIDATE, new Error("offline"));
    render(<ResetPassword />);
    expect(
      await screen.findByText(
        "This password reset link is invalid or has expired",
      ),
    ).toBeInTheDocument();
  });

  test("mismatched passwords are rejected client-side", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fillPasswords("longenough1", "different1");
    fireEvent.click(screen.getByRole("button", { name: "Reset Password" }));
    expect(await screen.findByText("Passwords do not match")).toBeInTheDocument();
    expect(resetCalls()).toHaveLength(0);
  });

  test("a short password is rejected client-side", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fillPasswords("short", "short");
    fireEvent.click(screen.getByRole("button", { name: "Reset Password" }));
    expect(
      await screen.findByText("Password must be at least 8 characters long"),
    ).toBeInTheDocument();
    expect(resetCalls()).toHaveLength(0);
  });

  test("submit is disabled until both fields are filled", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    expect(screen.getByRole("button", { name: "Reset Password" })).toBeDisabled();
    fillPasswords("longenough1", "longenough1");
    expect(
      screen.getByRole("button", { name: "Reset Password" }),
    ).not.toBeDisabled();
  });

  test("a valid submission posts the token and both passwords", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fillPasswords("longenough1", "longenough1");
    fireEvent.click(screen.getByRole("button", { name: "Reset Password" }));
    await waitFor(() =>
      expect(axiosInstance.post).toHaveBeenCalledWith(RESET, {
        token: "good-token",
        password: "longenough1",
        confirm_password: "longenough1",
      }),
    );
    expect(
      await screen.findByText("Password Reset Complete"),
    ).toBeInTheDocument();
  });

  test("success redirects to login after the delay", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fillPasswords("longenough1", "longenough1");
    fireEvent.click(screen.getByRole("button", { name: "Reset Password" }));
    await screen.findByText("Password Reset Complete");
    await vi.advanceTimersByTimeAsync(5000);
    expect(mockNavigate).toHaveBeenCalledWith("/login");
  });

  test("surfaces the server's detail when the reset is refused", async () => {
    refuse(RESET, {
      response: { data: { detail: "password previously used" } },
    });
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fillPasswords("longenough1", "longenough1");
    fireEvent.click(screen.getByRole("button", { name: "Reset Password" }));
    expect(
      await screen.findByText("password previously used"),
    ).toBeInTheDocument();
  });

  test("the back-to-login button navigates", async () => {
    render(<ResetPassword />);
    await screen.findByText("Reset Your Password");
    fireEvent.click(screen.getByRole("button", { name: "Back to Login" }));
    expect(mockNavigate).toHaveBeenCalledWith("/login");
  });
});
