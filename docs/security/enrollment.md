# Enrollment credentials: what a leaked one gives an attacker

Reviewed 2026-12-18 (ROADMAP 28.4, Enrollment).  `POST /api/host/register`
(and its sealed twin inside `/api/agent/sealed`) needs no login: it is how a
new agent introduces itself.  Two optional credentials ride along.

## The two credentials

| | Enrollment token (multi-tenancy) | Registration key (Phase 8.1) |
|---|---|---|
| Made by | control plane (Manage Tenants), first-boot snippets (Manage Tenants), provisioning bundle (Approve Host Registration, own tenant only), the server itself for bare-metal provisioning and child hosts | Approve Host Registration |
| Secret | `sme_` + 256 random bits; only its SHA-256 is stored | 256 random bits; stored as is |
| Scope | one tenant (+ optional site, access group) | one server; optional access group |
| Lifetime | 30 days unless another lifetime is chosen; "never" only when asked for explicitly (since 2026-12-18; it used to be the default); server-made ones 1 day | optional expiry |
| Uses | optional limit; server-made ones single use | optional limit |
| Approves the host | never: hosts arrive pending | only when the key has `auto_approve` |
| Use taken | one conditional UPDATE, only by a registration that creates a host | one conditional UPDATE (since 2026-12-18; it was read-then-write, so concurrent registrations could all take the last use) |

## A leaked enrollment token lets an attacker

* register NEW hosts into the token's tenant, each pending approval, until the
  token expires, runs out of uses, is revoked, or the tenant's host quota is
  reached;
* use up a limited token, so legitimate machines cannot enroll with it;
* fill the tenant's pending list with names of its choosing (an admin who
  approves one has approved a machine the attacker controls).

Registrations WITHOUT a credential also arrive pending.  Since 2026-12-18 they
stop once `security.max_pending_registrations` hosts (default 500, 0 = no
cap) wait for approval in the database they would go into: 429 with
Retry-After on `/host/register`, an error reply on the WebSocket, and one log
warning per database every 10 minutes (`backend/security/pending_cap.py`).
Registrations with a valid token or key are never refused by the cap.

## Re-enrolling a host

"Re-enroll Agent" (Approve Host Registration) issues a one-time code, valid
24 hours and shown once (`backend/security/agent_reenroll.py`).  The agent
that registers under the host's name with it (`security.reenroll_code`) gets
a new token; the old one, the old client certificate and the old
post-quantum identity key (`agent_pq_key`) are cleared, so the rebuilt agent
records its new key on its first connection
(`tests/test_agent_reenroll_identity.py`).  An unredeemed or wrong code
clears nothing.  Since
2026-12-18 nothing else re-enrolls a host: it used to clear the credential,
return the host to pending and hand its id to whichever agent registered its
name first.

## It does not let an attacker

* take over an existing host: a registration naming a host that exists gets
  neither its id nor its token, and since 2026-12-18 changes nothing on it
  (addresses, active flag, capabilities) unless it proves it is that host's
  agent (the nonce the host was created with, while unspent, or the host's
  own client certificate).  On the WebSocket, a session is bound only to the
  host whose token it proves (22.0, 28.5 `inbound_identity`);
* reach another tenant: the token names one tenant, and the host is created
  in that tenant's database.  A registration without a token naming a tenant
  host is refused (`_reject_if_fqdn_belongs_to_tenant`);
* receive commands: a pending host is sent nothing, and every command is
  signed for one host id (28.4 signed commands);
* mint further tokens, read the token list or learn the tenant's id (the
  registration reply carries only the host's own fields);
* guess other tokens: 256-bit secrets, and since 2026-12-18 an address with
  30 refused credentials in 10 minutes gets 429 for credential-carrying
  registrations until the window passes (`backend/security/enrollment_guard.py`,
  per server worker; valid enrollments never count).

## A leaked registration key

The same, except: it is not tenant-scoped (single-tenant servers), and a key
with `auto_approve` admits the attacker's hosts APPROVED.  An approved rogue
host can report fabricated inventory for itself, receives what is sent to
every host (fleet-wide jobs, deployed SSH keys and certificates aimed at a
group it was placed in), and counts against the license.  Keep
`auto_approve` keys short-lived and single- or few-use, and revoke one the
moment it may have leaked.  The key's `site_id` scope is not enforced:
registration keys are never synchronized between federation sites, so a key
only ever works on the server that made it.

## Tests

`tests/api/test_enrollment_limits_28_4.py` (30-day default lifetime, explicit
never, the pending-host cap on HTTP, WebSocket and heartbeat paths),
`tests/api/test_host.py::test_admin_reenroll_needs_the_code`,
`tests/test_enrollment_28_4.py` (registration naming an existing host, with
and without proof; a token for another tenant makes a new host; key use
limit, revoked and expired keys; the rate limit; provisioning tokens stay in
the caller's tenant), `tests/test_inbound_identity_28_5*.py` (the WebSocket
side), `tests/test_agent_identity.py` (22.0), `tests/test_tenant_enrollment_e2e.py`.
