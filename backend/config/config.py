# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module encapsulates the reading and processing of the config file
/etc/sysmanage.yaml and provides callers with a mechanism to access the
various properties specified therein.
"""

import copy
import os
import sys

import yaml

from backend.config.config_defaults import apply_defaults
from backend.config.dev_mode import (
    DEV_EXAMPLE_CONFIG,
    missing_config_message,
    resolve_fallback_config,
)

# Read/validate the configuration file
# Check environment variable first (for snap/containers), then system config
# Both names: the service units, the BSD rc scripts and sysmanage-migrate
# export SYSMANAGE_CONFIG, but only SYSMANAGE_CONFIG_PATH was read, so every
# config they pointed at was ignored instead of /etc/sysmanage.yaml
# (found 2026-11-05).
CONFIG_PATH = os.environ.get("SYSMANAGE_CONFIG_PATH") or os.environ.get(
    "SYSMANAGE_CONFIG"
)
if not CONFIG_PATH:
    # Check for system config first (security), then fall back to development config
    if os.name == "nt":  # Windows
        CONFIG_PATH = r"C:\ProgramData\SysManage\sysmanage.yaml"
    else:  # Unix-like (Linux, macOS, BSD)
        CONFIG_PATH = "/etc/sysmanage.yaml"

# Fallback to development config if system config doesn't exist:
# sysmanage-dev.yaml (a developer's own copy), and the .example (published
# jwt_secret) only in the explicit development mode -- see dev_mode.py.
if not os.path.exists(CONFIG_PATH):
    _SYSTEM_CONFIG_PATH = CONFIG_PATH
    CONFIG_PATH = resolve_fallback_config(CONFIG_PATH)
    if not os.path.exists(CONFIG_PATH) and os.path.exists(DEV_EXAMPLE_CONFIG):
        print(missing_config_message(_SYSTEM_CONFIG_PATH), file=sys.stderr)
        sys.exit(1)

try:
    with open(CONFIG_PATH, "r", encoding="utf-8") as file:
        config = yaml.safe_load(file)
        # Handle empty/comments-only YAML files
        if config is None:
            print(
                f"ERROR: Configuration file {CONFIG_PATH} is empty or contains only comments"
            )
            print("Please configure the file with valid YAML settings")
            sys.exit(1)
        # What the operator actually wrote, before built-in defaults are
        # merged in -- see file_has().
        _FILE_CONFIG = copy.deepcopy(config)
        apply_defaults(config, CONFIG_PATH)
except yaml.YAMLError as exc:
    if hasattr(exc, "problem_mark"):
        mark = exc.problem_mark
        # Error reading configuration file
        sys.exit(1)
    else:
        sys.exit(1)


def get_config():
    """
    This function allows a caller to retrieve the config object.
    """
    return config


def file_has(*path) -> bool:
    """True when sysmanage.yaml ITSELF sets ``path`` (e.g. "security",
    "jwt_auth_timeout") -- not when the value is a built-in default that
    apply_defaults() merged in.  The deprecation warning for YAML-sourced
    settings fires only for these; it used to fire for every default too,
    about twenty warnings per start for keys nobody had written."""
    node = globals().get("_FILE_CONFIG")
    if node is None:
        return True  # unknown provenance: keep the old (warning) behavior
    for part in path:
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    return node is not None


def _server_setting(key, yaml_getter, default=None, yaml_path=None):
    """Resolve a server-scoped operational setting (Phase 13.1.H).

    Reads the DB-backed Settings table first (via settings_service), falling
    back to the legacy ``sysmanage.yaml`` value with a one-time deprecation
    warning.  Late import keeps config.py free of a DB dependency at import
    time and avoids a cycle.  Best-effort: any failure yields the YAML value.
    """
    try:
        from backend.config import settings_service  # noqa: PLC0415

        return settings_service.get_setting(
            key, yaml_getter, default=default, yaml_path=yaml_path
        )
    except Exception:  # noqa: BLE001
        try:
            return yaml_getter()
        except Exception:  # noqa: BLE001
            return default


def _config_secret(name, yaml_getter, default=""):
    """Resolve a server-scoped secret (Phase 13.1.H, B-bucket).

    Reads the value from OpenBAO first (via secrets_service), falling back to the
    legacy ``sysmanage.yaml`` value with a one-time deprecation warning.  Late
    import keeps config.py DB/vault-free at import time.  Best-effort: any
    failure yields the YAML value.
    """
    try:
        from backend.config import secrets_service  # noqa: PLC0415

        return secrets_service.get_secret(name, yaml_getter, default=default)
    except Exception:  # noqa: BLE001
        try:
            return yaml_getter()
        except Exception:  # noqa: BLE001
            return default


def get_heartbeat_timeout_minutes():
    """
    Get the heartbeat timeout in minutes after which a host is considered down.
    """
    return _server_setting(
        "heartbeat_timeout",
        lambda: config["monitoring"]["heartbeat_timeout"],
        default=5,
        yaml_path=("monitoring", "heartbeat_timeout"),
    )


def get_max_failed_logins():
    """
    Get the maximum number of failed login attempts before account lockout.
    """
    return _server_setting(
        "max_failed_logins",
        lambda: config["security"]["max_failed_logins"],
        default=5,
        yaml_path=("security", "max_failed_logins"),
    )


def get_account_lockout_duration():
    """
    Get the account lockout duration in minutes.
    """
    return _server_setting(
        "account_lockout_duration",
        lambda: config["security"]["account_lockout_duration"],
        default=15,
        yaml_path=("security", "account_lockout_duration"),
    )


def _rate_limit_cfg():
    """Return the ``api.rate_limit`` config sub-dict (or empty)."""
    try:
        return config.get("api", {}).get("rate_limit", {}) or {}
    except Exception:  # noqa: BLE001 -- never let config shape break the limiter
        return {}


def get_rate_limit_enabled() -> bool:
    """Whether the request rate-limiter is active (Phase 13.2).

    Read from the in-memory config (NOT the DB) so it adds no per-request query.
    Disabled by default: per-IP limiting can throttle all users behind a shared
    reverse-proxy IP, so operators opt in and tune limits per deployment.  The
    ``SYSMANAGE_RATE_LIMIT_ENABLED`` env var overrides config (handy for e2e).
    """
    env = os.getenv("SYSMANAGE_RATE_LIMIT_ENABLED")
    if env is not None:
        return env.strip().lower() in ("1", "true", "yes", "on")
    return bool(_rate_limit_cfg().get("enabled", False))


def get_rate_limit_requests() -> int:
    """Max requests allowed per client per window (Phase 13.2). Default 1000."""
    try:
        return int(_rate_limit_cfg().get("requests", 1000))
    except (TypeError, ValueError):
        return 1000


def get_rate_limit_window_seconds() -> int:
    """Length of the rate-limit window in seconds (Phase 13.2). Default 60."""
    try:
        return int(_rate_limit_cfg().get("window_seconds", 60))
    except (TypeError, ValueError):
        return 60


def get_jwt_auth_timeout():
    """
    Get the JWT auth-token lifetime in seconds.  Phase 13.1.H: server setting
    (DB-backed, editable in Settings → Configuration), with a one-release
    ``sysmanage.yaml`` fallback.
    """
    return int(
        _server_setting(
            "jwt_auth_timeout",
            lambda: config["security"]["jwt_auth_timeout"],
            default=3600,
            yaml_path=("security", "jwt_auth_timeout"),
        )
    )


def get_jwt_refresh_timeout():
    """
    Get the JWT refresh-token lifetime in seconds.  Phase 13.1.H: server setting
    (DB-backed), with a one-release ``sysmanage.yaml`` fallback.
    """
    return int(
        _server_setting(
            "jwt_refresh_timeout",
            lambda: config["security"]["jwt_refresh_timeout"],
            default=86400,
            yaml_path=("security", "jwt_refresh_timeout"),
        )
    )


def get_cookie_domain():
    """
    Get the refresh-cookie ``Domain`` attribute, or ``None`` to scope the cookie
    to the serving host (RFC 6265 default -- what most deployments want).  Phase
    13.1.H: server setting (DB-backed), with a one-release ``sysmanage.yaml``
    fallback.  An empty value is normalized to ``None``.
    """
    value = _server_setting(
        "cookie_domain",
        lambda: config["security"].get("cookie_domain"),
        default=None,
        yaml_path=("security", "cookie_domain"),
    )
    return value or None


def get_admin_password():
    """
    Get the recovery-account password.  Phase 13.1.H: B-bucket secret read from
    OpenBAO, with a one-release ``sysmanage.yaml`` fallback.  The recovery
    account (see ``backend/api/auth.py``) still authenticates against this value;
    sourcing it from OpenBAO keeps the recovery credential out of plaintext YAML.
    The recovery-account *userid* stays in YAML -- it is a bootstrap identifier
    that must resolve even when the DB/vault is unavailable.
    """
    return _config_secret(
        "admin_password",
        lambda: config["security"].get("admin_password"),
        default="",
    )


def get_log_levels():
    """
    Get the pipe-separated logging levels configuration.
    """
    return config["logging"]["level"]


def get_log_format():
    """
    Get the logging format string.
    """
    return config["logging"]["format"]


def get_log_file():
    """
    Get the log file path if specified.
    """
    return config["logging"].get("file")


def _active_tenant():
    """Return the active tenant id for this request/context, or None.

    Set by the active-tenant middleware from the JWT when multi-tenancy is
    enabled; ``None`` in single-tenant / collapsed mode (the default).
    Best-effort: never raises.
    """
    try:
        from backend.persistence.tenant_context import (
            get_active_tenant,
        )  # noqa: PLC0415

        return get_active_tenant()
    except Exception:  # noqa: BLE001
        return None


def _smtp_password():
    """Resolve the SMTP password from OpenBAO, falling back to YAML.

    Phase 13.1.H / 13.1: the SMTP password is a secret (B-bucket) and a
    per-tenant concern; it moves to OpenBAO.  When a tenant is active, the
    tenant's secret takes precedence over the server/YAML fallback.
    """
    try:
        from backend.config import secrets_service  # noqa: PLC0415

        tenant_id = _active_tenant()
        if tenant_id:
            value = secrets_service.get_tenant_secret(
                tenant_id, "smtp_password", default=None
            )
            if value:
                return value
        return secrets_service.get_secret(
            "smtp_password",
            lambda: config.get("email", {}).get("smtp", {}).get("password", ""),
            default="",
        )
    except Exception:  # noqa: BLE001
        return config.get("email", {}).get("smtp", {}).get("password", "")


def _db_setting(key):
    """Return a setting's DB value, or None if unset/unavailable.

    Phase 13.1: when a tenant is active, the tenant-scoped value (in
    ``registry_tenant.settings``) takes precedence over the server-scoped
    value.  DB-only (no YAML fallback) so callers overlay it onto the existing
    config dict *only when an operator has set it* -- leaving the structure
    untouched otherwise.
    """
    try:
        from backend.config import settings_service  # noqa: PLC0415

        tenant_id = _active_tenant()
        if tenant_id:
            value = settings_service.get_tenant_setting(tenant_id, key, default=None)
            if value is not None:
                return value
        return settings_service.get_setting(key, default=None)
    except Exception:  # noqa: BLE001
        return None


# (smtp key, settings key) pairs that the Configuration UI can override.
_EMAIL_SMTP_OVERLAYS = (
    ("host", "email_host"),
    ("port", "email_port"),
    ("use_tls", "email_use_tls"),
    ("use_ssl", "email_use_ssl"),
    ("username", "email_username"),
)
_EMAIL_TOP_OVERLAYS = (
    ("from_address", "email_from_address"),
    ("from_name", "email_from_name"),
)


def _overlay_smtp(smtp: dict) -> dict:
    """Overlay DB-stored SMTP fields + the OpenBAO password onto ``smtp``."""
    for smtp_key, db_key in _EMAIL_SMTP_OVERLAYS:
        value = _db_setting(db_key)
        if value is not None:
            smtp[smtp_key] = value
    password = _smtp_password()
    if password:
        smtp["password"] = password
    return smtp


def get_email_config():
    """
    Get the complete email configuration.

    Phase 13.1.H: SMTP server fields configured in Settings → Configuration
    override ``sysmanage.yaml``; the SMTP password resolves from OpenBAO.
    """
    cfg = dict(config["email"])
    smtp = _overlay_smtp(dict(cfg.get("smtp", {})))
    cfg["smtp"] = smtp
    for top_key, db_key in _EMAIL_TOP_OVERLAYS:
        value = _db_setting(db_key)
        if value is not None:
            cfg[top_key] = value
    return cfg


def is_email_enabled():
    """
    Check if email functionality is enabled.

    Phase 13.1.H / 13.1: email config is operational/tenant-scoped.  When a
    tenant is active its value wins; otherwise read the server Settings DB,
    then fall back to ``sysmanage.yaml``.
    """
    tenant_value = _db_setting("email_enabled")
    if tenant_value is not None:
        return bool(tenant_value)
    return bool(
        _server_setting(
            "email_enabled",
            lambda: config["email"]["enabled"],
            default=False,
            yaml_path=("email", "enabled"),
        )
    )


def get_smtp_config():
    """
    Get SMTP server configuration.

    Phase 13.1.H: server fields set in Settings → Configuration override
    ``sysmanage.yaml``; the password resolves from OpenBAO.
    """
    return _overlay_smtp(dict(config["email"]["smtp"]))


def get_registry_config():
    """Return the registry / bootstrap database connection config.

    Phase 13.1: prefers the ``registry:`` block, falling back to the
    deprecated ``database:`` alias.  In collapsed (homelab) mode these
    are the same connection.  This is the single bootstrap pointer -- all
    per-tenant placement lives in the registry database as data, never
    in YAML.
    """
    return config.get("registry") or config.get("database")


def is_multitenancy_enabled() -> bool:
    """True when the multi-tenancy control plane is enabled (default False).

    When False (the default for homelab / on-prem / federated installs),
    the control-plane API does not mount and the partition resolver is
    hardwired to the single engine -- behavior is identical to today.

    The ``SYSMANAGE_MULTITENANCY`` env var, when set, overrides
    ``sysmanage.yaml`` entirely -- any explicit value wins. This is the escape
    hatch the e2e harness uses to force single-tenant mode
    (``SYSMANAGE_MULTITENANCY=false``) regardless of the box's config, so the
    Playwright suite never needs OpenBAO or provisioned tenant DBs. Mirrors the
    ``SYSMANAGE_DISABLE_EMAIL`` override used by the same harness.
    """
    override = os.environ.get("SYSMANAGE_MULTITENANCY")
    if override is not None:
        return override.strip().lower() in ("1", "true", "yes", "on")
    return bool(config.get("multitenancy", {}).get("enabled", False))


def is_self_service_provisioning_enabled() -> bool:
    """True when the control plane may provision tenant DBs itself (default False).

    Requires multi-tenancy to be enabled too.  When False, the auto-provision
    endpoint is refused and provisioning stays an operator/CLI task.
    """
    if not is_multitenancy_enabled():
        return False
    return bool(config.get("multitenancy", {}).get("self_service_provisioning", False))


def get_multitenancy_config():
    """Return the complete multitenancy configuration dict."""
    return config.get("multitenancy", {})


def get_vault_config():
    """
    Get the complete vault configuration.
    """
    return config["vault"]


def is_vault_enabled():
    """
    Check if vault functionality is enabled.
    """
    return config["vault"]["enabled"]


def is_post_quantum_in_fips_allowed() -> bool:
    """``security.post_quantum_in_fips`` in sysmanage.yaml (Bryan 2026-12-10).

    A FIPS-mode server normally refuses to require post-quantum key exchange:
    ML-KEM is in no FIPS 140-3 validated module yet.  An operator may allow
    it anyway, knowingly taking those connections outside the FIPS boundary;
    the server then warns at start and on the settings page.  Read from the
    file (not the Settings table) because the installers read it too, before
    any database exists (installer/nginx-pq/files/takeover.sh).
    """
    security = config.get("security") or {}
    return bool(security.get("post_quantum_in_fips", False))


def is_post_quantum_banner_shown() -> bool:
    """``security.post_quantum_banner`` in sysmanage.yaml (Bryan 2026-12-10).

    The banner on every page while hosts are classical (or this server's
    nginx cannot offer post-quantum) has no switch in the UI: an operator who
    must hide it sets this to false in the file.  Default: shown.  It never
    hides the error about refused classical connections."""
    security = config.get("security") or {}
    return bool(security.get("post_quantum_banner", True))


def is_server_certificate_banner_shown() -> bool:
    """``security.server_certificate_banner`` in sysmanage.yaml (28.29).

    The banner saying a stronger TLS certificate exists for this server (a
    post-quantum one, or one meeting current classical guidance) has no switch
    in the UI, as with the post-quantum migration banner: an operator who must
    hide it sets this to false in the file.  Default: shown."""
    security = config.get("security") or {}
    return bool(security.get("server_certificate_banner", True))


def get_vault_url():
    """
    Get the vault server URL.
    """
    return config["vault"]["url"]


def get_vault_token():
    """
    Get the vault authentication token.
    """
    return config["vault"]["token"]


def get_vault_mount_path():
    """
    Get the vault KV secrets engine mount path.
    """
    return config["vault"]["mount_path"]


def get_vault_database_mount_path():
    """
    Get the OpenBAO database-secrets-engine mount path (Phase 13.1.C).
    """
    return config.get("vault", {}).get("database_mount_path", "database")


def get_vault_timeout():
    """
    Get the vault connection timeout in seconds.
    """
    return config["vault"]["timeout"]


def is_vault_ssl_verification_enabled():
    """
    Check if SSL certificate verification is enabled for vault connections.
    """
    return config["vault"]["verify_ssl"]


def is_vault_dev_mode():
    """
    Check if vault is running in development mode.
    """
    return config["vault"]["dev_mode"]


def get_license_config():
    """
    Get the complete license configuration.
    """
    return config["license"]


def get_license_key():
    """
    Get the Pro+ license key.  Phase 13.1.H: secret -- OpenBAO first, YAML fallback.
    """
    return _config_secret(
        "license_key", lambda: config.get("license", {}).get("key", ""), default=""
    )


def is_license_configured():
    """
    Check if a license key is configured.
    """
    return bool(get_license_key())


def get_license_phone_home_url():
    """
    Get the license phone-home URL.  Phase 13.1.H: server setting (DB), YAML fallback.
    """
    return _server_setting(
        "license_phone_home_url",
        lambda: config["license"]["phone_home_url"],
        default="https://license.sysmanage.org",
        yaml_path=("license", "phone_home_url"),
    )


def get_license_phone_home_interval():
    """
    Get the license phone-home interval in hours.  Phase 13.1.H: server setting.
    """
    return _server_setting(
        "license_phone_home_interval_hours",
        lambda: config["license"]["phone_home_interval_hours"],
        default=24,
        yaml_path=("license", "phone_home_interval_hours"),
    )


def get_license_modules_path():
    """
    Get the path for storing downloaded Pro+ modules.
    """
    return config["license"]["modules_path"]


def get_custom_metrics_retention_days():
    """
    Get the retention window (in days) for custom-metric time-series samples.

    Rows in ``custom_metric_sample`` older than this are pruned by the
    background retention loop (``backend/services/custom_metric_retention.py``).
    Server setting (DB via settings_service), YAML fallback, default 90 days.
    """
    return _server_setting(
        "custom_metrics_retention_days",
        lambda: config["custom_metrics"]["retention_days"],
        default=90,
        yaml_path=("custom_metrics", "retention_days"),
    )


def get_server_role():
    """
    Return the server role: ``standard``, ``collector``, or ``repository``.

    Phase 11 air-gap topology -- same binary runs as either half of an
    air-gap pair, or as a standalone (``standard``) deployment.

    Phase 12: the role moved from ``sysmanage.yaml`` into the
    ``server_configuration`` DB singleton (set via Settings → Server
    Role).  We read it through the service, which defaults to
    ``standard`` if the DB isn't reachable yet.  Late import keeps the
    config module free of a DB dependency at import time.
    """
    from backend.services.server_config_service import (
        get_server_role as _db_get_server_role,
    )  # pylint: disable=import-outside-toplevel

    return _db_get_server_role()


def get_federation_role():
    """Return the federation role: ``none``, ``coordinator``, or ``site``.

    Phase 12 multi-site federation.  Independent of :func:`get_server_role`
    (a server can be an air-gap collector AND a federation site).  Lives in
    the ``server_configuration`` DB singleton (set via Settings → Server
    Role); defaults to ``none`` if the DB isn't reachable yet.
    """
    from backend.services.server_config_service import (
        get_federation_role as _db_get_federation_role,
    )  # pylint: disable=import-outside-toplevel

    return _db_get_federation_role()


def is_federation_coordinator() -> bool:
    """True when this server is a federation coordinator."""
    return get_federation_role() == "coordinator"


def is_federation_site() -> bool:
    """True when this server is a federation subordinate site."""
    return get_federation_role() == "site"


# Phase 12.7: Host geo-location config accessors.
#
# These intentionally return individual values rather than the dict
# so callers can't accidentally mutate the loaded config; matches the
# vault/license accessor pattern above.


def get_geo_lookup_config():
    """Return the complete geo_lookup configuration dict."""
    return config.get("geo_lookup", {})


def is_geo_lookup_enabled() -> bool:
    """Check if geo-location lookup is enabled.  Phase 13.1.H: server setting."""
    return bool(
        _server_setting(
            "geo_lookup_enabled",
            lambda: config.get("geo_lookup", {}).get("enabled", False),
            default=False,
            yaml_path=("geo_lookup", "enabled"),
        )
    )


def get_geo_lookup_database_path() -> str:
    """Filesystem path to the bundled GeoLite2-City.mmdb (bootstrap path -- YAML)."""
    return config.get("geo_lookup", {}).get(
        "database_path", "/var/lib/sysmanage/geoip/GeoLite2-City.mmdb"
    )


def get_geo_lookup_maxmind_license_key() -> str:
    """MaxMind license key for GeoLite2 downloads.  Empty -> ipapi.co only.

    Phase 13.1.H: secret -- OpenBAO first, YAML fallback.
    """
    return _config_secret(
        "maxmind_license_key",
        lambda: config.get("geo_lookup", {}).get("maxmind_license_key", ""),
        default="",
    )


def get_geo_lookup_refresh_interval_hours() -> int:
    """Hours between background-task GeoLite2 refresh runs (default 168 = 7d).

    Phase 13.1.H: server setting (DB), YAML fallback.
    """
    return int(
        _server_setting(
            "geo_lookup_refresh_interval_hours",
            lambda: config.get("geo_lookup", {}).get("refresh_interval_hours", 168),
            default=168,
            yaml_path=("geo_lookup", "refresh_interval_hours"),
        )
    )


def is_geo_lookup_ipapi_fallback_enabled() -> bool:
    """Whether to query ipapi.co when the local GeoLite2 DB misses.

    Phase 13.1.H: server setting (DB), YAML fallback.  Off unless an admin
    turns it on: it sends host addresses to a third party (2026-12-14).
    """
    return bool(
        _server_setting(
            "geo_lookup_ipapi_fallback_enabled",
            lambda: config.get("geo_lookup", {}).get("ipapi_fallback_enabled", False),
            default=False,
            yaml_path=("geo_lookup", "ipapi_fallback_enabled"),
        )
    )


def is_collector():
    """True when this server is the public-side of an air-gap pair."""
    return get_server_role() == "collector"


def is_repository():
    """True when this server is the private-side of an air-gap pair."""
    return get_server_role() == "repository"


# Phase 12: air-gap manifest signing/verification key locations.


def get_airgap_signing_key_file() -> str:
    """Filesystem path to the collector's ed25519 private signing PEM."""
    return config.get("airgap", {}).get(
        "signing_key_file", "/var/lib/sysmanage/airgap/collector-ed25519.pem"
    )


def get_airgap_collector_public_key_dir() -> str:
    """Directory of trusted collector public-key PEMs (repository side).

    A directory rather than a single file so multiple collectors and
    key rotation work: the repository verifies a manifest against each
    pubkey in the dir, matched by the envelope's signer_fingerprint.
    """
    return config.get("airgap", {}).get(
        "collector_public_key_dir", "/var/lib/sysmanage/airgap/trusted-collectors"
    )


def get_federation_identity_key_file() -> str:
    """Filesystem path to this server's ed25519 federation identity PEM."""
    return config.get("federation", {}).get(
        "identity_key_file", "/var/lib/sysmanage/federation/identity-ed25519.pem"
    )


def get_federation_peer_public_key_dir() -> str:
    """Directory of trusted federation peer public-key PEMs.

    A directory (not a single file) so a coordinator can hold several
    sites' keys and vice versa, and key rotation just adds a new file.
    """
    return config.get("federation", {}).get(
        "peer_public_key_dir", "/var/lib/sysmanage/federation/trusted-peers"
    )


def get_federation_tls_cert_file() -> str:
    """Filesystem path to this server's federation TLS certificate PEM.

    A self-signed X.509 cert the enrollment handshake presents for mutual-TLS
    pinning (the private key sits next to it as ``<stem>-key.pem``).  Auto-
    generated on demand so the operator never has to mint or paste a cert.
    """
    return config.get("federation", {}).get(
        "tls_cert_file", "/var/lib/sysmanage/federation/identity-cert.pem"
    )


def is_https_enabled() -> bool:
    """True when the API is configured to serve HTTPS.

    The server runs TLS only when BOTH ``api.certFile`` and ``api.keyFile``
    are set (see ``backend/main.py``); otherwise it serves plain HTTP.
    """
    api = config.get("api", {}) or {}
    return bool(api.get("certFile") and api.get("keyFile"))


def is_dev_mode() -> bool:
    """True when this deployment is plain HTTP (no TLS) -- treated as dev.

    Security checks that would impede local testing (e.g. federation
    certificate-pin enforcement) auto-relax in dev mode, so an operator
    running over HTTP never has to flip a switch.  Configure
    ``api.certFile`` + ``api.keyFile`` (i.e. run HTTPS) and the same checks
    enforce automatically.
    """
    return not is_https_enabled()


def federation_enforce_cert_pinning() -> bool:
    """Whether to ENFORCE federation request signatures on the wire.

    Every federation request between a coordinator and a site carries a
    signature made with the sender's pinned federation key; this decides
    whether the receiver refuses one that is missing or does not verify.

    Enforced on every real deployment.  This used to follow
    :func:`is_https_enabled`, but the shipped topology terminates TLS in
    nginx and leaves ``api.certFile`` unset, so a production coordinator and
    its sites never checked a signature at all and a bearer token alone
    could push policies and commands (ROADMAP 28.4).  Now only an explicit
    development box relaxes it: ``SYSMANAGE_DEV_MODE=1`` or a top-level
    ``dev_mode: true`` in sysmanage.yaml, and then only while the backend
    itself has no TLS.  ``federation.enforce_signatures`` (true / false)
    overrides the derived answer when an operator sets it.
    """
    explicit = (config.get("federation") or {}).get("enforce_signatures")
    if isinstance(explicit, bool):
        return explicit
    if is_https_enabled():
        return True
    from backend.config.dev_mode import (  # pylint: disable=import-outside-toplevel
        dev_mode_enabled,
    )
    from backend.config.runtime_mode import (  # pylint: disable=import-outside-toplevel
        is_dev_mode as _runtime_dev_mode,
    )

    return not (dev_mode_enabled() or _runtime_dev_mode(config))


def federation_accept_legacy_signatures() -> bool:
    """Whether a federation request signed only the old way is accepted.

    The old signature covers the request body alone: it binds no path, no
    time and no nonce, so a captured request verifies forever.  The current
    one (``X-Federation-Signature-V2``) binds the method, the path, a
    timestamp and a nonce as well.  Peers send both.  Refused by default
    since 28.4 (Bryan, 2026-12-18); ``federation.accept_legacy_signatures:
    true`` accepts it again (logged every time) while a peer that predates
    version-2 signatures is upgraded.
    """
    value = (config.get("federation") or {}).get("accept_legacy_signatures")
    return value if isinstance(value, bool) else False


def is_airgap_verify_strict() -> bool:
    """When True, the repository rejects unsigned / HMAC-fallback manifests."""
    return bool(config.get("airgap", {}).get("verify_strict", True))
