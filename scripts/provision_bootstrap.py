#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
One-time provisioning bootstrap for SysManage multi-tenancy (Phase 13.1).

Run ONCE by an operator who legitimately holds Postgres-superuser and
OpenBAO-admin credentials.  It mints the *least-privilege* identity the running
server then uses for self-service tenant provisioning, so the long-running web
process never holds superuser/root:

  1. Enables OpenBAO's ``database`` secrets engine (idempotent).
  2. Creates a Postgres ``provisioner`` role with ONLY ``CREATEDB`` +
     ``CREATEROLE`` (not superuser, not the app's data-runtime user), and
     membership of ``pg_signal_backend`` so deleting a tenant can end the
     server's pooled connections to its database before dropping it (it can
     never end a superuser's).
  3. Stores the provisioner credential in OpenBAO at
     ``<mount>/data/sysmanage/provisioner`` so the server can read it
     just-in-time.
  4. Writes a scoped OpenBAO policy (``sysmanage-provisioner``) limited to the
     paths self-service provisioning needs -- attach it to the server's token /
     AppRole rather than handing the server a root token.

Idempotent: safe to re-run.  Secrets are never printed.

On a packaged single-node server, as root, nothing needs passing: the OpenBAO
token comes from the appliance's init material and the role is applied through
the local Postgres superuser (peer auth)::

    sudo sysmanage-provision-bootstrap

Example (remote Postgres, explicit credentials):
    python scripts/provision_bootstrap.py \\
        --bao-addr http://127.0.0.1:8200 --bao-token "$ROOT_TOKEN" \\
        --pg-host localhost --pg-port 5432 \\
        --pg-superuser postgres --pg-superuser-password secret
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess  # nosec B404
import sys
import tempfile
import urllib.error
import urllib.request


def _bao(addr, token, method, path, payload=None):
    """Minimal OpenBAO API call; returns (status, parsed_json|None)."""
    url = f"{addr.rstrip('/')}/v1/{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-Vault-Token", token)
    req.add_header("Content-Type", "application/json")
    try:
        # URL is the operator-configured OpenBAO address (trusted config, not
        # user input) -- no SSRF surface; this is an operator-run bootstrap CLI.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
            body = resp.read().decode() or "{}"
            return resp.status, json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as exc:
        body = exc.read().decode()
        try:
            return exc.code, json.loads(body) if body.strip() else None
        except json.JSONDecodeError:
            return exc.code, None


def _enable_database_engine(addr, token, db_mount):
    """Enable the database secrets engine at db_mount if not already mounted."""
    status, mounts = _bao(addr, token, "GET", "sys/mounts")
    if status == 200 and isinstance(mounts, dict):
        # KV-style response: the mount appears as "<db_mount>/".
        data = mounts.get("data", mounts)
        if f"{db_mount}/" in data:
            print(f"[ok] database secrets engine already enabled at '{db_mount}'")
            return
    status, _ = _bao(
        addr, token, "POST", f"sys/mounts/{db_mount}", {"type": "database"}
    )
    if status in (200, 204):
        print(f"[ok] enabled database secrets engine at '{db_mount}'")
    else:
        raise SystemExit(f"[fail] could not enable database engine (HTTP {status})")


def _create_pg_provisioner_direct(args, provisioner_password):
    """Create/ensure the provisioner role by connecting as a superuser (password auth)."""
    import psycopg  # noqa: PLC0415
    from psycopg import sql  # noqa: PLC0415

    conn = psycopg.connect(
        host=args.pg_host,
        port=args.pg_port,
        user=args.pg_superuser,
        password=args.pg_superuser_password,
        dbname=args.pg_db,
        connect_timeout=10,
    )
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pg_roles WHERE rolname = %s", (args.provisioner_user,)
            )
            exists = cur.fetchone() is not None
            role = sql.Identifier(args.provisioner_user)
            verb = "ALTER" if exists else "CREATE"
            # psycopg: ``verb`` is a fixed literal and the role name goes through
            # sql.Identifier (safe quoting).  The password is inlined as a quoted
            # sql.Literal, NOT a %s bind param: CREATE/ALTER ROLE is a utility
            # statement, and psycopg3 sends %s as a server-side parameter ($1),
            # which PostgreSQL rejects there ("syntax error at or near $1").
            # sql.Literal does the safe escaping, so this is not an injection risk.
            cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                sql.SQL(
                    verb + " ROLE {} WITH LOGIN CREATEDB CREATEROLE PASSWORD {}"
                ).format(role, sql.Literal(provisioner_password)),
            )
            # Without it a tenant's database cannot be dropped while the
            # server's workers hold pooled connections to it (lab, 2026-12-02).
            # A fixed statement; the role name is quoted by sql.Identifier.
            cur.execute(  # nosemgrep: python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                sql.SQL("GRANT pg_signal_backend TO {}").format(role)
            )
            print(
                f"[ok] {'updated' if exists else 'created'} provisioner role "
                f"'{args.provisioner_user}'"
            )
    finally:
        conn.close()


def _provisioner_sql(args, provisioner_password):
    """Idempotent role-creation SQL for the provisioner.

    The password is URL-safe (no quotes), so embedding it in a single-quoted
    SQL literal is safe.
    """
    role = args.provisioner_user
    # Validate the identifier so it can't break out of the SQL -- this is
    # applied by a superuser, so we never want surprises in it.
    if not re.match(r"^[a-z_][a-z0-9_]*\Z", role):
        raise SystemExit(f"[fail] invalid --provisioner-user identifier: {role!r}")
    # role is identifier-validated above; password is URL-safe (no quotes);
    # applied by the operator themselves -- not a runtime query.
    return (  # nosec B608
        "DO $$\nBEGIN\n"
        f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN\n"
        f'    ALTER ROLE "{role}" WITH LOGIN CREATEDB CREATEROLE '
        f"PASSWORD '{provisioner_password}';\n"
        "  ELSE\n"
        f'    CREATE ROLE "{role}" WITH LOGIN CREATEDB CREATEROLE '
        f"PASSWORD '{provisioner_password}';\n"
        "  END IF;\nEND\n$$;\n"
        f'GRANT pg_signal_backend TO "{role}";\n'
    )


def _emit_pg_provisioner_sql(args, provisioner_password):
    """Write the role SQL to a 0600 file for the operator to apply.

    Returns the file path.  Mode 0600 so the generated provisioner password
    isn't world-readable.
    """
    sql_text = _provisioner_sql(args, provisioner_password)
    fd, path = tempfile.mkstemp(prefix="sysmanage_provisioner_", suffix=".sql")
    with os.fdopen(fd, "w") as handle:
        handle.write(sql_text)
    os.chmod(path, 0o600)
    return path


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "")


def _as_superuser_command(args):
    """argv prefix that runs psql as the local Postgres superuser, or None.

    Only as root, against a Postgres on this machine (peer auth over the
    local socket), and only when psql and a way to switch user exist.
    """
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    if args.pg_host not in _LOCAL_HOSTS or not shutil.which("psql"):
        return None
    for runner in (
        ["runuser", "-u", args.pg_superuser, "--"],
        ["sudo", "-u", args.pg_superuser],
        ["doas", "-u", args.pg_superuser],
    ):
        if shutil.which(runner[0]):
            return runner
    return None


def _apply_pg_provisioner_sql(args, provisioner_password):
    """Apply the role SQL through psql as the local superuser (peer auth).

    The SQL goes over stdin, so the password never touches the disk.
    Returns True on success, False when this machine can't do it directly.
    """
    runner = _as_superuser_command(args)
    if runner is None:
        return False
    # argv is fixed apart from validated config values; no shell is involved.
    result = subprocess.run(  # nosec B603
        runner
        + ["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-p", str(args.pg_port)]
        + ["-d", args.pg_db],
        input=_provisioner_sql(args, provisioner_password),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if result.returncode != 0:
        print(
            f"[warn] applying the provisioner role via psql failed: "
            f"{result.stderr.strip()}",
            file=sys.stderr,
        )
        return False
    print(f"[ok] provisioner role '{args.provisioner_user}' applied via local psql")
    return True


# A source checkout's OpenBAO (`make start-openbao`) keeps its root token
# here, 0600 and its operator's own; `make provision-bootstrap` failed on
# gdr-t14 (2026-12-05) because only the packaged init.json was looked at.
_CHECKOUT_CREDENTIALS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".vault_credentials"
)


def _checkout_root_token():
    try:
        with open(_CHECKOUT_CREDENTIALS, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("ROOT_TOKEN="):
                    return line.split("=", 1)[1].strip() or None
    except OSError:
        return None  # no source checkout here: the other sources are tried
    return None


def _bao_token(args):
    """The OpenBAO admin token: --bao-token, BAO_TOKEN, the appliance's
    init material (root-only), or a source checkout's .vault_credentials,
    in that order."""
    if args.bao_token:
        return args.bao_token
    if os.environ.get("BAO_TOKEN"):
        return os.environ["BAO_TOKEN"]
    try:
        with open(args.bao_init_file, encoding="utf-8") as handle:
            token = json.load(handle).get("root_token")
    except (OSError, ValueError):
        token = None
    token = token or _checkout_root_token()
    if not token:
        raise SystemExit(
            "[fail] no OpenBAO admin token: pass --bao-token, set BAO_TOKEN, "
            f"run as root so {args.bao_init_file} can be read, or (from a source "
            f"checkout) keep ROOT_TOKEN in {_CHECKOUT_CREDENTIALS}"
        )
    return token


def _store_provisioner_secret(addr, token, vault_mount, args, provisioner_password):
    """Store the provisioner credential in OpenBAO (KV v2)."""
    path = f"{vault_mount}/data/sysmanage/provisioner"
    payload = {
        "data": {
            "host": args.pg_host,
            "port": str(args.pg_port),
            "user": args.provisioner_user,
            "password": provisioner_password,
            "sslmode": args.pg_sslmode,
        }
    }
    status, _ = _bao(addr, token, "POST", path, payload)
    if status in (200, 204):
        print("[ok] stored provisioner credential in OpenBAO (sysmanage/provisioner)")
    else:
        raise SystemExit(f"[fail] could not store provisioner secret (HTTP {status})")


def _existing_provisioner_password(addr, token, vault_mount, user):
    """The provisioner password an earlier run stored, for the same role.

    A re-run without --provisioner-password used to make a NEW password and
    ALTER the role to it, while every existing tenant's OpenBAO database
    connection still held the old one -- OpenBAO then issued no credentials
    for any existing tenant (2026-12-04).  Re-running keeps the password."""
    status, body = _bao(addr, token, "GET", f"{vault_mount}/data/sysmanage/provisioner")
    data = ((body or {}).get("data") or {}).get("data") or {} if status == 200 else {}
    if data.get("user") == user and data.get("password"):
        return data["password"]
    return None


def _write_scoped_policy(addr, token, vault_mount, db_mount):
    """Write the least-privilege policy for the server's provisioning identity."""
    policy = f"""
# SysManage self-service provisioning -- least privilege.
path "sys/mounts/{db_mount}" {{ capabilities = ["create", "update", "read"] }}
path "{db_mount}/config/*"   {{ capabilities = ["create", "update", "read", "delete"] }}
path "{db_mount}/roles/*"    {{ capabilities = ["create", "update", "read", "delete"] }}
path "{db_mount}/creds/*"    {{ capabilities = ["read"] }}
path "{vault_mount}/data/sysmanage/provisioner" {{ capabilities = ["read"] }}
# Backup multi-tenancy: each tenant's own backup key mount, and its token
# through the role below (one fixed policy, written here, never by the
# server: writing policies would let its token grant itself anything).  Only
# delete, for the per-tenant policies of tenants made before 2026-12-20.
path "sys/mounts/{TENANT_VAULT_PREFIX}*" {{ capabilities = ["create", "update", "read", "delete"] }}
path "sys/policies/acl/{TENANT_VAULT_PREFIX}*" {{ capabilities = ["delete"] }}
path "auth/token/create/{TENANT_VAULT_ROLE}" {{ capabilities = ["create", "update"] }}
path "auth/token/revoke-accessor" {{ capabilities = ["update"] }}
# Support-grant leases, through their own role (no sudo on auth/token/create).
path "auth/token/create/{SUPPORT_LEASE_ROLE}" {{ capabilities = ["create", "update"] }}
""".strip()
    status, _ = _bao(
        addr,
        token,
        "PUT",
        "sys/policies/acl/sysmanage-provisioner",
        {"policy": policy},
    )
    if status in (200, 204):
        print("[ok] wrote OpenBAO policy 'sysmanage-provisioner'")
        print(
            "     attach it to the server's token/AppRole -- do NOT give the "
            "server a root token."
        )
    else:
        raise SystemExit(f"[fail] could not write policy (HTTP {status})")


TENANT_VAULT_PREFIX = "sysmanage-backup-"
TENANT_VAULT_ROLE = "sysmanage-tenant-backup"
TENANT_VAULT_POLICY = "sysmanage-tenant-backup"
SUPPORT_LEASE_ROLE = "sysmanage-support-lease"


def tenant_vault_policy(token_accessor):
    """Every tenant backup key token's policy: the mount named after the
    token's entity alias (the tenant id).  Identical to
    openbao_init_unseal.tenant_backup_policy (a test checks)."""
    mount = TENANT_VAULT_PREFIX + (
        "{{identity.entity.aliases." + token_accessor + ".name}}"
    )
    return "\n".join(
        [
            f'path "{mount}/data/*" '
            '{ capabilities = ["create", "read", "update", "delete", "list"] }',
            f'path "{mount}/metadata/*" {{ capabilities = ["read", "list", "delete"] }}',
            'path "auth/token/renew-self" { capabilities = ["update"] }',
            'path "auth/token/lookup-self" { capabilities = ["read"] }',
        ]
    )


def _write_tenant_vault_policy(addr, token):
    status, body = _bao(addr, token, "GET", "sys/auth")
    mounts = (body or {}).get("data") or body or {}
    accessor = (mounts.get("token/") or {}).get("accessor") if status == 200 else None
    if not accessor:
        raise SystemExit("[fail] could not find OpenBAO's token auth mount")
    status, _ = _bao(
        addr,
        token,
        "PUT",
        f"sys/policies/acl/{TENANT_VAULT_POLICY}",
        {"policy": tenant_vault_policy(accessor)},
    )
    if status not in (200, 204):
        raise SystemExit(f"[fail] could not write the tenant policy (HTTP {status})")
    print(f"[ok] wrote OpenBAO policy '{TENANT_VAULT_POLICY}'")


def _write_tenant_vault_role(addr, token):
    """The token role each tenant's backup key token is minted through: the
    one fixed tenant policy, an entity alias shaped like a tenant id, orphan,
    periodic (renewed while used)."""
    _write_tenant_vault_policy(addr, token)
    status, _ = _bao(
        addr,
        token,
        "POST",
        f"auth/token/roles/{TENANT_VAULT_ROLE}",
        {
            "allowed_policies": [TENANT_VAULT_POLICY],
            "allowed_policies_glob": [],
            "allowed_entity_aliases": ["*-*-*-*-*"],
            "orphan": True,
            "renewable": True,
            "token_period": "768h",
            "token_no_default_policy": True,
        },
    )
    if status in (200, 204):
        print(f"[ok] wrote OpenBAO token role '{TENANT_VAULT_ROLE}'")
    else:
        raise SystemExit(
            f"[fail] could not write the tenant token role (HTTP {status})"
        )
    # A support grant's lease: orphan, non-renewable, default policy only.
    status, _ = _bao(
        addr,
        token,
        "POST",
        f"auth/token/roles/{SUPPORT_LEASE_ROLE}",
        {"allowed_policies": ["default"], "orphan": True, "renewable": False},
    )
    if status in (200, 204):
        print(f"[ok] wrote OpenBAO token role '{SUPPORT_LEASE_ROLE}'")
    else:
        raise SystemExit(
            f"[fail] could not write the support lease token role (HTTP {status})"
        )


def _write_server_policy(addr, token, vault_mount, db_mount):
    """Write the base policy for the server's *runtime* identity.

    Covers exactly what the data plane needs: KV read/write on its own mount,
    dynamic DB credential leasing, and the lease lifecycle.  Combined with
    ``sysmanage-provisioner``, this lets the server run on a least-privilege
    token instead of a root token.
    """
    policy = f"""
# SysManage server runtime -- least privilege.
# KV v2 secrets the app stores/reads (config bag, per-tenant secrets, secrets engine).
path "{vault_mount}/data/*"     {{ capabilities = ["create", "read", "update", "delete", "list"] }}
path "{vault_mount}/metadata/*" {{ capabilities = ["read", "list", "delete"] }}
# Dynamic per-tenant database credentials + their lease lifecycle.
path "{db_mount}/creds/*"           {{ capabilities = ["read"] }}
path "sys/leases/renew"             {{ capabilities = ["update"] }}
path "sys/leases/revoke"            {{ capabilities = ["update"] }}
# revoke-prefix needs sudo; only under the database mount's credentials
# (tenant deletion ends the tenant's leases).
path "sys/leases/revoke-prefix/{db_mount}/creds/*" {{ capabilities = ["update", "sudo"] }}
""".strip()
    status, _ = _bao(
        addr, token, "PUT", "sys/policies/acl/sysmanage-server", {"policy": policy}
    )
    if status in (200, 204):
        print("[ok] wrote OpenBAO policy 'sysmanage-server'")
    else:
        raise SystemExit(f"[fail] could not write server policy (HTTP {status})")


def _issue_server_token(addr, token):
    """Create a renewable, periodic, least-privilege token for the server.

    Carries ``sysmanage-server`` + ``sysmanage-provisioner`` -- everything the
    runtime + self-service provisioning need, and nothing else.  Printed (not
    auto-installed) so the operator adopts it deliberately and can verify
    before pointing the server at it.
    """
    status, body = _bao(
        addr,
        token,
        "POST",
        "auth/token/create",
        {
            "policies": ["sysmanage-server", "sysmanage-provisioner"],
            "period": "768h",  # periodic → renewable indefinitely by the server
            "renewable": True,
            "display_name": "sysmanage-server",
            "no_parent": True,
        },
    )
    if status not in (200, 204) or not isinstance(body, dict):
        raise SystemExit(f"[fail] could not issue server token (HTTP {status})")
    client_token = (body.get("auth") or {}).get("client_token")
    if not client_token:
        raise SystemExit("[fail] token create returned no client_token")
    print("[ok] issued least-privilege server token (sysmanage-server + provisioner)")
    print(
        "     Install it where the server reads its token, then restart:\n"
        "       sudo install -m 0640 -o sysmanage /dev/stdin "
        "/etc/sysmanage/openbao-token <<'EOF'\n"
        f"       {client_token}\n"
        "       EOF\n"
        "     Verify the server can still read/write its secrets before retiring "
        "the root token."
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bao-addr", default="http://127.0.0.1:8200")
    parser.add_argument(
        "--bao-token",
        default="",
        help="OpenBAO admin/root token (default: BAO_TOKEN, then --bao-init-file)",
    )
    parser.add_argument(
        "--bao-init-file",
        default="/var/lib/openbao/init.json",
        help="Appliance init material holding the root token (root-only)",
    )
    parser.add_argument("--vault-mount", default="secret", help="KV v2 mount path")
    parser.add_argument("--db-mount", default="database", help="DB secrets mount path")
    parser.add_argument("--pg-host", default="localhost")
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-db", default="postgres")
    parser.add_argument("--pg-superuser", default="postgres")
    parser.add_argument("--pg-superuser-password", default="")
    parser.add_argument("--pg-sslmode", default="prefer")
    parser.add_argument("--provisioner-user", default="sysmanage_provisioner")
    parser.add_argument(
        "--provisioner-password",
        default="",
        help="Provisioner role password; if omitted, the one an earlier run stored "
        "in OpenBAO is kept, else a strong one is generated.",
    )
    parser.add_argument(
        "--issue-server-token",
        action="store_true",
        help="Also issue a least-privilege, renewable server token (printed, "
        "not installed) so the server can stop using a root token.",
    )
    args = parser.parse_args(argv)
    args.bao_token = _bao_token(args)

    provisioner_password = (
        args.provisioner_password
        or _existing_provisioner_password(
            args.bao_addr, args.bao_token, args.vault_mount, args.provisioner_user
        )
        or secrets.token_urlsafe(32)
    )

    print("=== SysManage provisioning bootstrap ===")
    # OpenBAO setup + store the provisioner credential (same password the PG
    # role gets) so the server can read it.  Done first so it's consistent
    # whether PG is created directly or via the emitted SQL.
    _enable_database_engine(args.bao_addr, args.bao_token, args.db_mount)
    _store_provisioner_secret(
        args.bao_addr, args.bao_token, args.vault_mount, args, provisioner_password
    )
    _write_scoped_policy(args.bao_addr, args.bao_token, args.vault_mount, args.db_mount)
    _write_server_policy(args.bao_addr, args.bao_token, args.vault_mount, args.db_mount)
    _write_tenant_vault_role(args.bao_addr, args.bao_token)
    if args.issue_server_token:
        _issue_server_token(args.bao_addr, args.bao_token)

    # Postgres provisioner role.  If a superuser password is supplied, do it
    # directly; otherwise (peer auth, the Ubuntu default) emit a 0600 SQL file
    # for the operator to apply via `sudo -u postgres psql`.
    pending_sql = None
    if args.pg_superuser_password:
        _create_pg_provisioner_direct(args, provisioner_password)
    elif not _apply_pg_provisioner_sql(args, provisioner_password):
        pending_sql = _emit_pg_provisioner_sql(args, provisioner_password)

    print("=== bootstrap complete ===")
    if pending_sql:
        print(
            "[action required] No Postgres superuser password given (peer auth).\n"
            "Apply the provisioner role with your superuser.  Use a stdin "
            "redirect (NOT -f) so your shell reads the 0600 file -- the postgres "
            "user can't open it directly:\n"
            f"  sudo -u postgres psql -d postgres < {pending_sql}\n"
            f"then delete it:  rm {pending_sql}\n"
        )
    print(
        "Then enable self-service in sysmanage.yaml:\n"
        "  multitenancy:\n    enabled: true\n    self_service_provisioning: true\n"
        "and restart the server."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
