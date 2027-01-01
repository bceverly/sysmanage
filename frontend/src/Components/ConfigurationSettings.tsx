// Copyright (c) 2024-2027 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  CircularProgress,
  Divider,
  FormControlLabel,
  FormHelperText,
  Snackbar,
  Switch,
  TextField,
  Typography,
} from "@mui/material";
import SaveIcon from "@mui/icons-material/Save";
import { useTranslation } from "react-i18next";

import {
  ServerSetting,
  serverSettingsService,
} from "../Services/serverSettings";
import { SecurityRoles } from "../Services/permissions";
import { usePermission } from "../Services/usePermission";
import SendTestEmailButton from "./SendTestEmailButton";

// Human-friendly labels + group order. Defaults double as the English copy
// so the panel is usable before locale files are translated.
const GROUP_ORDER = [
  "security",
  "monitoring",
  "message_queue",
  "geolocation",
  "engine_updates",
  "email",
];

const GROUP_LABELS: Record<string, [string, string]> = {
  security: ["configuration.group.security", "Security & Sessions"],
  monitoring: ["configuration.group.monitoring", "Monitoring"],
  message_queue: ["configuration.group.messageQueue", "Message Queue"],
  email: ["configuration.group.email", "Email"],
};

const FIELD_LABELS: Record<string, [string, string]> = {
  heartbeat_timeout: [
    "configuration.field.heartbeatTimeout",
    "Heartbeat timeout (minutes)",
  ],
  max_failed_logins: [
    "configuration.field.maxFailedLogins",
    "Max failed logins before lockout",
  ],
  account_lockout_duration: [
    "configuration.field.lockoutDuration",
    "Account lockout duration (minutes)",
  ],
  jwt_auth_timeout: [
    "configuration.field.jwtAuthTimeout",
    "Access token lifetime (seconds)",
  ],
  jwt_refresh_timeout: [
    "configuration.field.jwtRefreshTimeout",
    "Refresh token lifetime (seconds)",
  ],
  cookie_domain: [
    "configuration.field.cookieDomain",
    "Cookie domain (blank = host only)",
  ],
  mq_expiration_minutes: [
    "configuration.field.mqExpiration",
    "Message expiration (minutes)",
  ],
  mq_cleanup_minutes: [
    "configuration.field.mqCleanup",
    "Cleanup interval (minutes)",
  ],
  email_enabled: ["configuration.field.emailEnabled", "Email enabled"],
  email_host: ["configuration.field.emailHost", "SMTP host"],
  email_port: ["configuration.field.emailPort", "SMTP port"],
  email_use_tls: ["configuration.field.emailUseTls", "Use STARTTLS"],
  email_use_ssl: ["configuration.field.emailUseSsl", "Use SSL/TLS"],
  email_username: ["configuration.field.emailUsername", "SMTP username"],
  email_from_address: ["configuration.field.emailFromAddress", "From address"],
  email_from_name: ["configuration.field.emailFromName", "From name"],
  email_password: ["configuration.field.emailPassword", "SMTP password"],
};

// Labels in the { key, def } shape the i18n gates read (scripts/
// i18n_validate.py KEY_PROP_REFERENCE), so these are translated in every
// locale.  Checked before GROUP_LABELS / FIELD_LABELS.
type Label = { key: string; def: string };

const LABELS: Record<string, Label> = {
  geolocation: { key: "configuration.group.geolocation", def: "Geolocation" },
  geo_lookup_enabled: {
    key: "configuration.field.geoLookupEnabled",
    def: "Look up host locations in the local GeoLite2 database",
  },
  geo_lookup_ipapi_fallback_enabled: {
    key: "configuration.field.geoLookupIpapi",
    def: "Ask ipapi.co when the local database has no answer",
  },
  // Pro+ live engine updates (moved out of sysmanage.yaml, 2026-12-26).
  engine_updates: {
    key: "configuration.group.engineUpdates",
    def: "Pro+ engine updates",
  },
  engine_swap_check_minutes: {
    key: "configuration.field.engineSwapCheckMinutes",
    def: "Check for updated engines every (minutes)",
  },
  engine_swap_drain_seconds: {
    key: "configuration.field.engineSwapDrainSeconds",
    def: "Time running requests keep the old engine (seconds)",
  },
  engine_recycle_mb: {
    key: "configuration.field.engineRecycleMb",
    def: "Replace a server process when old engines hold (MB)",
  },
  engine_recycle_hours: {
    key: "configuration.field.engineRecycleHours",
    def: "Or when the oldest old engine is this old (hours)",
  },
  engine_recycle_quiet_minutes: {
    key: "configuration.field.engineRecycleQuietMinutes",
    def: "Wait up to this long for a quiet moment (minutes)",
  },
  engine_recycle: {
    key: "configuration.field.engineRecycle",
    def: "Replace server processes that hold old engine versions",
  },
};

// A note shown under a field.  The ipapi.co one is a privacy note: turning it
// on sends host addresses to a third party.
const FIELD_HELP: Record<string, Label> = {
  geo_lookup_enabled: {
    key: "configuration.help.geoLookupEnabled",
    def: "The database is read on this server; no host address leaves it.",
  },
  engine_swap_check_minutes: {
    key: "configuration.help.engineSwapCheckMinutes",
    def: "How often each server process looks for an engine update the server has downloaded and switches to it without a restart.",
  },
  engine_recycle_mb: {
    key: "configuration.help.engineRecycleMb",
    def: "Old engine versions stay in memory after a switch. The process is replaced at a quiet moment, starting the new one first, so no request is dropped.",
  },
  engine_recycle: {
    key: "configuration.help.engineRecycle",
    def: "PostgreSQL only. A change takes effect the next time SysManage starts.",
  },
  geo_lookup_ipapi_fallback_enabled: {
    key: "configuration.help.geoLookupIpapi",
    def: "Privacy: when this is on, the public IP address of each host the local database cannot place is sent to ipapi.co, a third-party service. Off by default.",
  },
};

const labelPair = (
  id: string,
  table: Record<string, [string, string]>,
): [string, string] => {
  const label = LABELS[id];
  return label ? [label.key, label.def] : table[id] || [id, id];
};

type SettingValue = number | boolean | string;

const ConfigurationSettings: React.FC = () => {
  const { t } = useTranslation();
  const [settings, setSettings] = useState<ServerSetting[]>([]);
  const [values, setValues] = useState<Record<string, SettingValue>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedOpen, setSavedOpen] = useState(false);
  // Saving and the test email need Manage Server Settings (the server checks).
  const canManage = usePermission(SecurityRoles.MANAGE_SERVER_SETTINGS);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await serverSettingsService.get();
      setSettings(data);
      const v: Record<string, SettingValue> = {};
      data.forEach((s) => {
        v[s.key] = s.value;
      });
      setValues(v);
    } catch {
      setError(
        t("configuration.loadError", "Failed to load configuration settings."),
      );
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const grouped = useMemo(() => {
    const map: Record<string, ServerSetting[]> = {};
    settings.forEach((s) => {
      const list = map[s.group] || [];
      list.push(s);
      map[s.group] = list;
    });
    return map;
  }, [settings]);

  const setValue = (key: string, value: SettingValue) => {
    setValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    try {
      const updated = await serverSettingsService.update(values);
      setSettings(updated);
      setSavedOpen(true);
    } catch (err: unknown) {
      // A refused value (below a setting's minimum) comes back as a
      // translated 422 detail; show it instead of the generic message.
      const detail = (err as { response?: { data?: { detail?: unknown } } })
        ?.response?.data?.detail;
      setError(
        typeof detail === "string" && detail
          ? detail
          : t("configuration.saveError", "Failed to save configuration settings."),
      );
    } finally {
      setSaving(false);
    }
  };

  if (loading) {
    return (
      <Box sx={{ display: "flex", justifyContent: "center", p: 4 }}>
        <CircularProgress />
      </Box>
    );
  }

  return (
    <Box>
      <Typography variant="h6" gutterBottom>
        {t("configuration.title", "Configuration")}
      </Typography>
      <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
        {t(
          "configuration.description",
          "Server-wide operational settings. Saved values are stored in the database and override sysmanage.yaml.",
        )}
      </Typography>

      {error && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {GROUP_ORDER.filter((g) => grouped[g]?.length).map((group) => {
        const [labelKey, labelDefault] = labelPair(group, GROUP_LABELS);
        return (
          <Card key={group} variant="outlined" sx={{ mb: 2 }}>
            <CardContent>
              <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
                {t(labelKey, labelDefault)}
              </Typography>
              <Divider sx={{ my: 1.5 }} />
              <Box
                sx={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 2,
                  maxWidth: 480,
                }}
              >
                {grouped[group].map((s) => {
                  const [fk, fd] = labelPair(s.key, FIELD_LABELS);
                  const label = t(fk, fd);
                  if (s.type === "secret") {
                    // Write-only: the value is never sent from the server; a
                    // blank submission leaves the stored secret unchanged.
                    return (
                      <TextField
                        key={s.key}
                        label={label}
                        type="password"
                        size="small"
                        autoComplete="new-password"
                        value={String(values[s.key] ?? "")}
                        onChange={(e) => setValue(s.key, e.target.value)}
                        placeholder={
                          s.configured
                            ? t(
                                "configuration.secretSet",
                                "•••••••• (stored -- leave blank to keep)",
                              )
                            : t("configuration.secretUnset", "Not set")
                        }
                        helperText={
                          s.configured
                            ? t(
                                "configuration.secretSetHelp",
                                "A password is stored in OpenBAO. Type a new one to replace it.",
                              )
                            : t(
                                "configuration.secretUnsetHelp",
                                "Stored securely in OpenBAO, not in the database.",
                              )
                        }
                        slotProps={{ inputLabel: { shrink: true } }}
                        fullWidth
                      />
                    );
                  }
                  if (s.type === "bool") {
                    const help = FIELD_HELP[s.key];
                    return (
                      <Box key={s.key}>
                        <FormControlLabel
                          control={
                            <Switch
                              checked={Boolean(values[s.key])}
                              onChange={(e) =>
                                setValue(s.key, e.target.checked)
                              }
                            />
                          }
                          label={label}
                        />
                        {help && (
                          <FormHelperText sx={{ mt: 0 }}>
                            {t(help.key, help.def)}
                          </FormHelperText>
                        )}
                      </Box>
                    );
                  }
                  const fieldHelp = FIELD_HELP[s.key];
                  return (
                    <TextField
                      key={s.key}
                      label={label}
                      type={s.type === "int" ? "number" : "text"}
                      size="small"
                      helperText={
                        fieldHelp ? t(fieldHelp.key, fieldHelp.def) : undefined
                      }
                      value={values[s.key] ?? ""}
                      onChange={(e) =>
                        setValue(
                          s.key,
                          s.type === "int"
                            ? Number(e.target.value)
                            : e.target.value,
                        )
                      }
                      fullWidth
                    />
                  );
                })}
              </Box>
              {group === "email" && canManage && (
                <Box sx={{ mt: 2 }}>
                  <SendTestEmailButton />
                </Box>
              )}
            </CardContent>
          </Card>
        );
      })}

      {canManage && (
        <Box sx={{ mt: 2 }}>
          <Button
            variant="contained"
            startIcon={saving ? <CircularProgress size={18} /> : <SaveIcon />}
            onClick={handleSave}
            disabled={saving}
            sx={{ whiteSpace: "nowrap", flexShrink: 0 }}
          >
            {t("configuration.save", "Save")}
          </Button>
        </Box>
      )}

      <Snackbar
        open={savedOpen}
        autoHideDuration={3000}
        onClose={() => setSavedOpen(false)}
        message={t("configuration.saved", "Configuration saved.")}
      />
    </Box>
  );
};

export default ConfigurationSettings;
