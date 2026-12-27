# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every route reachable without a console login, and why (Lucky 13, #7).

A route not listed here must carry an authentication dependency
(``AUTH_DEPENDENCIES``).  Adding a route here is a security decision: say
what authenticates the caller instead, or why the response is public.
"""

AUTH_DEPENDENCIES = frozenset(
    {"JWTBearer", "get_current_user", "require_authenticated_user"}
)

_SIGN_IN = "signing in: the caller has no session yet"
_AGENT = (
    "agent endpoint: authenticated by the host token / registration flow in the handler"
)
_SCIM = "SCIM: the IdP's bearer token is checked in the handler (scim._authenticate)"
_FED_STUB = (
    "federation wire protocol, unlicensed stub: answers {licensed: false}, no data, "
    "no action; the licensed engine checks the site's sync bearer token"
)
_HEALTH = "health probe for load balancers and monitoring; no data"

PUBLIC_ROUTES = {
    ("POST", "/api/v1/login"): _SIGN_IN,
    (
        "POST",
        "/api/v1/refresh",
    ): "authenticated by the refresh-token cookie in the handler",
    ("POST", "/api/auth/mfa/verify"): _SIGN_IN + " (second factor of a pending login)",
    ("POST", "/api/auth/mfa/email/request"): _SIGN_IN
    + " (second factor of a pending login)",
    ("POST", "/api/auth/mfa/passkey/options"): _SIGN_IN
    + " (passkey second factor: the pending token is checked in the handler)",
    ("POST", "/api/auth/mfa/passkey/verify"): _SIGN_IN
    + " (passkey second factor: the pending token is checked in the handler)",
    ("POST", "/api/auth/passkey/login/options"): _SIGN_IN
    + " (passwordless: a single-use challenge only, no account data; per-IP limit)",
    ("POST", "/api/auth/passkey/login/verify"): _SIGN_IN
    + " (passwordless: the passkey's signature over a server challenge is the login)",
    (
        "GET",
        "/api/auth/passkeys/environment",
    ): "whether this server's address allows passkeys (the sign-in page asks); no account data",
    (
        "GET",
        "/api/v1/server-info",
    ): "product name only before sign-in; the rest needs a token",
    (
        "GET",
        "/metrics/custom-metrics",
    ): "Prometheus scrape convention (no JWT); restrict by network -- see module docstring",
    (
        "GET",
        "/api/v1/airgap/collector/runs/{run_id}/iso-download",
    ): "short-lived download token checked in the handler",
    (
        "GET",
        "/api/v1/airgap-bundles/{bundle_id}/download-stream",
    ): "short-lived download token checked in the handler",
    (
        "GET",
        "/api/v1/federation/tls-cert",
    ): "public certificate for federation peers to pin",
    (
        "GET",
        "/api/v1/federation/transport-pin",
    ): "public TLS key hashes, signed with the federation key the peer pinned",
    ("GET", "/api/auth/oidc/{provider_id}/start"): _SIGN_IN + " (OIDC redirect)",
    ("GET", "/api/auth/oidc/{provider_id}/callback"): _SIGN_IN
    + " (OIDC code + state verified in the handler)",
    (
        "GET",
        "/api/auth/saml/{provider_id}/metadata",
    ): "public SAML SP metadata for the IdP",
    ("GET", "/api/auth/saml/{provider_id}/start"): _SIGN_IN + " (SAML redirect)",
    ("POST", "/api/auth/saml/{provider_id}/acs"): _SIGN_IN
    + " (signed SAML assertion verified in the handler)",
    ("GET", "/api/auth/sso/providers"): "login page lists the sign-in buttons",
    ("POST", "/api/auth/login/discover"): "login page step one: an email's sign-in "
    "methods, by domain only",
    ("POST", "/api/auth/sso/session"): _SIGN_IN
    + " (one-time HttpOnly SSO hand-off cookie)",
    ("POST", "/api/scim/v2/{provider_id}/Users"): _SCIM,
    ("GET", "/api/scim/v2/{provider_id}/Users"): _SCIM,
    ("GET", "/api/scim/v2/{provider_id}/Users/{user_id}"): _SCIM,
    ("PUT", "/api/scim/v2/{provider_id}/Users/{user_id}"): _SCIM,
    ("PATCH", "/api/scim/v2/{provider_id}/Users/{user_id}"): _SCIM,
    ("DELETE", "/api/scim/v2/{provider_id}/Users/{user_id}"): _SCIM,
    ("POST", "/api/agent/auth"): _AGENT,
    ("WS", "/api/agent/connect"): _AGENT,
    ("POST", "/api/agent/installation-complete"): _AGENT,
    ("POST", "/api/agent/poll"): _AGENT,
    # The poll-key document is public on purpose: an ML-KEM / X25519 public
    # key signed by the server's ML-DSA identity key, which agents check
    # against their pin; it carries no secret and changes nothing.
    ("GET", "/api/agent/pq-poll-key"): "sealed polling: a signed public key "
    "(backend/security/pq_poll.py); no secret, no state change",
    # Same credentials as the plain poll, carried INSIDE the seal (connection
    # token + host token, checked by agent_poll.serve_poll).
    ("POST", "/api/agent/poll-sealed"): _AGENT,
    # Dispatches only to the agent secret endpoints in SEALED_ROUTES, each of
    # which checks the same credentials, carried inside the seal.
    ("POST", "/api/agent/sealed"): _AGENT,
    # Where nginx sends an agent it refuses for classical key exchange: always
    # answers 426, only records the attempt (pq_refusals, capped, throttled).
    ("GET", "/api/agent/pq-refused"): "records a refused classical agent "
    "connection and answers 426; changes nothing else",
    ("POST", "/api/agent/pq-refused"): "records a refused classical agent "
    "connection and answers 426; changes nothing else",
    ("PUT", "/api/agent/pq-refused"): "records a refused classical agent "
    "connection and answers 426; changes nothing else",
    ("DELETE", "/api/agent/pq-refused"): "records a refused classical agent "
    "connection and answers 426; changes nothing else",
    # Same credentials as the poll (connection token + X-Host-Token), and
    # releases only the asking host's own pending run's keys, once.
    ("POST", "/api/agent/backup-key"): _AGENT,
    # 28.3: the same poll credentials; answers the publisher's SHA-256 of the
    # newest release's package files, signed for the asking host.
    ("POST", "/api/agent/package-hashes"): _AGENT,
    # 2026-12-27: the same poll credentials; answers a statement signed for the
    # asking host that moves its root helper from a deleted host's id.
    ("POST", "/api/agent/helper-rebind"): _AGENT,
    # iCloud backup (24.12): the same poll credentials, and each releases only
    # the asking storage host's own running job's password or two-factor code.
    ("POST", "/api/agent/cloud-backup-secret"): _AGENT,
    ("POST", "/api/agent/cloud-backup-code"): _AGENT,
    # The off-site cloud copy (27.3): the same poll credentials; releases only
    # the asking storage host's own pending run's credentials and key, once.
    ("POST", "/api/agent/offsite-cloud-secret"): _AGENT,
    # Agent mutual TLS (25.10): the poll's credentials; signs a certificate
    # for the asking host only, from a request for a key the host made.
    ("POST", "/api/agent/certificate"): _AGENT,
    (
        "GET",
        "/api/agent/server-identity",
    ): "public: the server's CA and a statement signed by its identity key -- "
    "agents verify the signature, so serving it to anyone discloses nothing secret",
    (
        "POST",
        "/api/host/register",
    ): "agent enrollment: creates a PENDING host an administrator must approve",
    (
        "GET",
        "/api/certificates/server-fingerprint",
    ): "public: agents pin the server certificate",
    ("GET", "/api/certificates/ca-certificate"): "public: agents trust the server's CA",
    ("POST", "/api/v1/forgot-password"): _SIGN_IN
    + " (always answers the same; rate limited)",
    ("POST", "/api/v1/reset-password"): "authenticated by the single-use reset token",
    ("POST", "/api/v1/validate-reset-token"): "checks a single-use reset token "
    + "(in the body since 28.5, never the URL; rate limited)",
    (
        "POST",
        "/api/v1/invitations/validate",
    ): "checks a single-use invitation token (in the body since 28.5; rate limited)",
    (
        "POST",
        "/api/v1/invitations/accept",
    ): "authenticated by the single-use invitation token",
    (
        "GET",
        "/api/v1/reporting/screenshots/{report_id}",
    ): "static placeholder image (escaped)",
    (
        "HEAD",
        "/api/v1/reporting/screenshots/{report_id}",
    ): "static placeholder image (escaped)",
    (
        "OPTIONS",
        "/api/v1/reporting/screenshots/{report_id}",
    ): "static placeholder image (escaped)",
    ("POST", "/api/v1/federation/sites/enrollment/complete"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/enrollment/{token}/complete"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/rollups/hosts"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/rollups/compliance"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/rollups/vulnerabilities"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/rollups/backups"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/host-directory"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/command-results"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/metadata"): _FED_STUB,
    ("POST", "/api/v1/federation/sites/{site_id}/secret-lease-requests"): _FED_STUB,
    ("GET", "/"): "landing response; no data",
    ("GET", "/api/health"): _HEALTH,
    ("HEAD", "/api/health"): _HEALTH,
    ("GET", "/api/health/db"): _HEALTH,
    ("HEAD", "/api/health/db"): _HEALTH,
    ("GET", "/api/health/secrets"): _HEALTH,
    ("HEAD", "/api/health/secrets"): _HEALTH,
}
