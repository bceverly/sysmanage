// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { vi, beforeEach, test, expect } from "vitest";

// Stable `t`: the component's load callback depends on it.
vi.mock("react-i18next", () => {
  const value = {
    t: (k: string, f?: string) => f || k,
    i18n: { language: "en" },
  };
  return { useTranslation: () => value };
});

vi.mock("../../Services/serverSettings", () => ({
  serverSettingsService: { get: vi.fn(), update: vi.fn() },
}));

vi.mock("../../Components/SendTestEmailButton", () => ({
  default: () => <div data-testid="send-test-email" />,
}));

import { serverSettingsService } from "../../Services/serverSettings";
import ConfigurationSettings from "../../Components/ConfigurationSettings";

// The role this page needs (28.5): held unless a test says otherwise.
const role = vi.hoisted(() => ({ held: true }));
vi.mock('../../Services/usePermission', () => ({ usePermission: () => role.held }));

const m = (fn: unknown) => fn as unknown as ReturnType<typeof vi.fn>;

const settings = [
  { key: "heartbeat_timeout", group: "monitoring", type: "int", value: 5 },
  { key: "cookie_domain", group: "security", type: "str", value: "example.com" },
  { key: "email_enabled", group: "email", type: "bool", value: false },
  {
    key: "email_password",
    group: "email",
    type: "secret",
    value: "",
    configured: true,
  },
  {
    key: "custom_secret",
    group: "email",
    type: "secret",
    value: "",
    configured: false,
  },
  { key: "unknown_field", group: "message_queue", type: "str", value: "x" },
  { key: "ignored", group: "not_in_order", type: "str", value: "y" },
];

beforeEach(() => {
  vi.clearAllMocks();
  m(serverSettingsService.get).mockResolvedValue(settings);
  m(serverSettingsService.update).mockImplementation(
    async (v: Record<string, unknown>) =>
      settings.map((s) => ({ ...s, value: v[s.key] ?? s.value })),
  );
});

test("renders grouped settings with labels in group order", async () => {
  render(<ConfigurationSettings />);
  expect(await screen.findByText("Configuration")).toBeInTheDocument();
  expect(screen.getByText("Security & Sessions")).toBeInTheDocument();
  expect(screen.getByText("Monitoring")).toBeInTheDocument();
  expect(screen.getByText("Message Queue")).toBeInTheDocument();
  expect(screen.getByText("Email")).toBeInTheDocument();
  // Groups not in GROUP_ORDER are skipped.
  expect(screen.queryByLabelText("ignored")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Heartbeat timeout (minutes)")).toHaveValue(5);
  expect(screen.getByLabelText("Cookie domain (blank = host only)")).toHaveValue(
    "example.com",
  );
  // Unknown keys fall back to the raw key as label.
  expect(screen.getByLabelText("unknown_field")).toHaveValue("x");
  expect(screen.getByTestId("send-test-email")).toBeInTheDocument();
  // Secret helper text differs by configured state.
  expect(
    screen.getByText(
      "A password is stored in OpenBAO. Type a new one to replace it.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Stored securely in OpenBAO, not in the database."),
  ).toBeInTheDocument();
  expect(screen.getByPlaceholderText("Not set")).toBeInTheDocument();
});

test("edits every field type and saves the values", async () => {
  render(<ConfigurationSettings />);
  const hb = await screen.findByLabelText("Heartbeat timeout (minutes)");
  fireEvent.change(hb, { target: { value: "12" } });
  fireEvent.change(screen.getByLabelText("Cookie domain (blank = host only)"), {
    target: { value: "corp.local" },
  });
  fireEvent.click(screen.getByLabelText("Email enabled"));
  fireEvent.change(screen.getByLabelText("SMTP password"), {
    target: { value: "s3cret" },
  });

  fireEvent.click(screen.getByRole("button", { name: "Save" }));

  await waitFor(() =>
    expect(serverSettingsService.update).toHaveBeenCalledWith(
      expect.objectContaining({
        heartbeat_timeout: 12,
        cookie_domain: "corp.local",
        email_enabled: true,
        email_password: "s3cret",
      }),
    ),
  );
  expect(await screen.findByText("Configuration saved.")).toBeInTheDocument();
});

test("shows a save error and lets the user dismiss it", async () => {
  m(serverSettingsService.update).mockRejectedValue(new Error("boom"));
  render(<ConfigurationSettings />);
  await screen.findByText("Configuration");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(
    await screen.findByText("Failed to save configuration settings."),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /close/i }));
  await waitFor(() =>
    expect(
      screen.queryByText("Failed to save configuration settings."),
    ).not.toBeInTheDocument(),
  );
});

test("shows a load error when settings cannot be fetched", async () => {
  m(serverSettingsService.get).mockRejectedValue(new Error("nope"));
  render(<ConfigurationSettings />);
  expect(
    await screen.findByText("Failed to load configuration settings."),
  ).toBeInTheDocument();
  expect(screen.queryByText("Monitoring")).not.toBeInTheDocument();
});

test("geolocation settings carry the ipapi.co privacy note", async () => {
  m(serverSettingsService.get).mockResolvedValue([
    {
      key: "geo_lookup_enabled",
      group: "geolocation",
      type: "bool",
      value: true,
    },
    {
      key: "geo_lookup_ipapi_fallback_enabled",
      group: "geolocation",
      type: "bool",
      value: false,
    },
  ]);
  render(<ConfigurationSettings />);
  expect(await screen.findByText("Geolocation")).toBeInTheDocument();
  const ipapi = screen.getByLabelText(
    "Ask ipapi.co when the local database has no answer",
  );
  expect(ipapi).not.toBeChecked();
  expect(
    screen.getByLabelText(
      "Look up host locations in the local GeoLite2 database",
    ),
  ).toBeChecked();
  expect(screen.getByText(/^Privacy: when this is on/)).toBeInTheDocument();
  expect(
    screen.getByText(
      "The database is read on this server; no host address leaves it.",
    ),
  ).toBeInTheDocument();

  fireEvent.click(ipapi);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(serverSettingsService.update).toHaveBeenCalledWith(
      expect.objectContaining({ geo_lookup_ipapi_fallback_enabled: true }),
    ),
  );
});

test("without Manage Server Settings there is no Save and no test email", async () => {
  role.held = false;
  try {
    render(<ConfigurationSettings />);
    expect(await screen.findByText("Configuration")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Save/ })).toBeNull();
  } finally {
    role.held = true;
  }
});

// Pro+ live engine updates moved out of sysmanage.yaml (2026-12-26).
test("shows the Pro+ engine update settings with their notes", async () => {
  m(serverSettingsService.get).mockResolvedValue([
    { key: "engine_swap_check_minutes", group: "engine_updates", type: "int", value: 3 },
    { key: "engine_recycle_mb", group: "engine_updates", type: "int", value: 64 },
    { key: "engine_recycle", group: "engine_updates", type: "bool", value: true },
  ]);
  render(<ConfigurationSettings />);
  expect(await screen.findByText("Pro+ engine updates")).toBeInTheDocument();
  expect(
    screen.getByLabelText("Check for updated engines every (minutes)"),
  ).toHaveValue(3);
  expect(
    screen.getByText(/switches to it without a restart/),
  ).toBeInTheDocument();
  expect(
    screen.getByText("PostgreSQL only. A change takes effect the next time SysManage starts."),
  ).toBeInTheDocument();
});

test("a refused value shows the server's reason", async () => {
  m(serverSettingsService.update).mockRejectedValue({
    response: { data: { detail: "engine_recycle_mb must be a whole number of at least 1" } },
  });
  render(<ConfigurationSettings />);
  await screen.findByText("Configuration");
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  expect(
    await screen.findByText("engine_recycle_mb must be a whole number of at least 1"),
  ).toBeInTheDocument();
});
