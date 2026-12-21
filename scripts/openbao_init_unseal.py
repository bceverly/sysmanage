#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Idempotent OpenBAO initialize + unseal for a single-node SysManage appliance.

OpenBAO boots **sealed** and must be initialized once and unsealed on every
start before it can serve secrets.  This script makes that hands-off:

  * waits for the local OpenBAO listener to come up;
  * if OpenBAO is **uninitialized**, initializes it (1 key share / threshold
    1 -- a single-node local appliance, auto-unsealed from local material)
    and writes the root token + unseal key(s) to a **root-owned, 0600** file;
  * if OpenBAO is **sealed**, reads that file and unseals it;
  * if OpenBAO is already **unsealed**, does nothing.

Designed to run as a systemd/rc oneshot ordered after the OpenBAO service and
before the SysManage service, AND to be safe to re-run at any time.  Uses only
the Python standard library (urllib) so it works with the system interpreter
during package post-install, before the SysManage venv exists.

Seal-key handling rationale: storing the unseal material locally (locked-down
perms) is the documented shipping mechanism -- it is what makes air-gapped
deployments (where cloud-KMS auto-unseal is unreachable) come up cleanly, and
an air-gapped network is hardened by design.  See
docs/planning/openbao-deployment-and-airgap.md §6.

The key file is never ``sysmanage.yaml``: the config is read by the service
user and travels with every copy of the config, so the unseal key there would
open OpenBAO for anyone holding a copy (ROADMAP 25.9).

Auto-unseal (optional): when ``openbao.hcl`` carries a ``seal`` stanza
(``transit`` against another OpenBAO / Vault, or a cloud KMS), OpenBAO
unseals itself on start.  This script then initializes with *recovery* keys
instead of unseal keys, never submits a key, and waits for the seal to unseal
it -- saying plainly if the key service cannot be reached.  The recovery key
and root token still go to the same root-only key file.
"""

import argparse
import contextlib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

DEFAULT_ADDR = "http://127.0.0.1:8200"
DEFAULT_KEYFILE = "/var/lib/openbao/init.json"
# How long an auto-unseal seal gets to reach its key service and unseal.
AUTO_UNSEAL_WAIT_SECONDS = 60


def _api(
    addr: str,
    path: str,
    method: str = "GET",
    payload=None,
    timeout: int = 5,
    token: str = None,
):
    """Call the OpenBAO HTTP API; return (status_code, parsed_json|None)."""
    url = f"{addr.rstrip('/')}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Vault-Token", token)
    try:
        # URL is the local OpenBAO admin endpoint (loopback); not user input.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            body = resp.read().decode() or "{}"
            return resp.status, json.loads(body)
    except urllib.error.HTTPError as exc:
        body = exc.read().decode() or "{}"
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, None


def _wait_for_listener(addr: str, attempts: int = 30, delay: float = 1.0) -> bool:
    """Poll the seal-status endpoint until OpenBAO answers."""
    for _ in range(attempts):
        try:
            status, body = _api(addr, "/v1/sys/seal-status")
            if status == 200 and body is not None:
                return True
        except (urllib.error.URLError, OSError) as exc:
            # Listener not up yet -- retry after the sleep below.
            logger.debug("OpenBAO listener not ready yet: %s", exc)
        time.sleep(delay)
    return False


def _write_private(path: str, text: str, mode: int, gid=None) -> None:
    """Replace ``path`` with ``text`` without ever writing through a link.

    This runs as root, and on older installs the directory belonged to the
    service account (/etc/sysmanage) or to OpenBAO's (/var/lib/openbao).
    Opening the path itself followed whatever that account had put there: a
    symlink to /etc/shadow was truncated, written and then handed over by a
    path chown (2026-12-08).  So the content goes to a NEW file (mkstemp:
    O_CREAT | O_EXCL, never following a link), gets its mode and owner
    through the open descriptor, and is renamed over the name -- a rename
    replaces the directory entry, never the file a link points at.
    """
    import tempfile  # noqa: PLC0415

    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=directory, prefix=f".{os.path.basename(path)}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), mode)
            if gid is not None and hasattr(os, "fchown"):
                os.fchown(handle.fileno(), -1, gid)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        # The temp file may already be gone; the original error matters more.
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _write_keyfile(keyfile: str, payload: dict) -> None:
    """Write init material with restrictive perms (root-owned, 0600)."""
    _write_private(keyfile, json.dumps(payload), 0o600)


def _unseal(addr: str, keys) -> bool:
    """Submit unseal keys until OpenBAO reports unsealed."""
    for key in keys:
        status, body = _api(addr, "/v1/sys/unseal", "PUT", {"key": key})
        if status == 200 and body is not None and not body.get("sealed", True):
            return True
    _, body = _api(addr, "/v1/sys/seal-status")
    return bool(body) and not body.get("sealed", True)


def _root_token(keyfile: str):
    """Read the root token from the init keyfile, or None."""
    try:
        with open(keyfile, encoding="utf-8") as handle:
            return json.load(handle).get("root_token")
    except (OSError, ValueError):
        return None


def _write_app_token(app_token_file: str, owner, token: str) -> None:
    """Write an app-readable OpenBAO token file (0640, optionally chowned).

    The data-plane app (running as the service user,
    not root) reads this to authenticate to the local OpenBAO, so no token
    lives in sysmanage.yaml.  The token is the least-privilege app token
    (``ensure_app_token``), never the root token unless that could not be
    made (ROADMAP 28.5).
    """
    gid = None
    if owner:
        try:
            import grp  # noqa: PLC0415

            gid = grp.getgrnam(owner).gr_gid
        except (KeyError, ImportError) as exc:
            # No such group (or no grp module, on Windows): the file is still
            # written 0640 and usable by root.
            # Logs only the lookup failure -- no token value.
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            logger.debug("app token group lookup failed: %s", exc)
    # Root keeps the file; the service reads it through its group.  It was
    # chowned to the service account, which then owned a copy of OpenBAO's
    # root token it could replace (2026-12-08).
    _write_private(app_token_file, token, 0o640, gid)
    print(f"App OpenBAO token written to {app_token_file} (0640).")


# ---------------------------------------------------------------------------
# The server's own token: least privilege (ROADMAP 28.5).  It used to be the
# root token, which reads and rewrites everything in OpenBAO, every tenant's
# backup keys included.  The app token holds one policy, APP_POLICY: exactly
# the paths the server and its engines call (KV on its own mount, dynamic
# database credentials and their leases, tenant provisioning, the tenants'
# backup-key mounts through their token role, and support-grant leases
# through their own token role).  It is periodic: renewed here on every
# OpenBAO start and by the server itself (auth/token/renew-self).
# ---------------------------------------------------------------------------

APP_POLICY = "sysmanage-app"
APP_TOKEN_PERIOD = "768h"
SUPPORT_LEASE_ROLE = "sysmanage-support-lease"
TENANT_BACKUP_PREFIX = "sysmanage-backup-"
TENANT_BACKUP_ROLE = "sysmanage-tenant-backup"
# One fixed policy for every tenant's backup key token, written here as root.
# It reaches ``sysmanage-backup-<name>`` where <name> is the token's entity
# alias, which the server sets to the tenant id when it mints the token.  The
# server used to write a policy per tenant itself: holding create/update on
# sys/policies/acl/sysmanage-backup-* and a role that mints any of those, its
# token could write a policy granting everything and mint a token with it
# (root in all but name; found 2026-12-20).  Now it writes no policy at all.
TENANT_BACKUP_POLICY = "sysmanage-tenant-backup"


def app_policy(kv_mount: str = "secret", db_mount: str = "database") -> str:
    """The HCL of the server's own policy."""
    return f"""
# SysManage server -- least privilege (written by openbao_init_unseal.py).
path "{kv_mount}/data/*"     {{ capabilities = ["create", "read", "update", "delete", "list"] }}
path "{kv_mount}/metadata/*" {{ capabilities = ["read", "list", "delete"] }}
path "{db_mount}/creds/*"    {{ capabilities = ["read"] }}
path "{db_mount}/config/*"   {{ capabilities = ["create", "update", "read", "delete"] }}
path "{db_mount}/roles/*"    {{ capabilities = ["create", "update", "read", "delete"] }}
path "sys/mounts/{db_mount}" {{ capabilities = ["create", "update", "read"] }}
path "sys/leases/renew"      {{ capabilities = ["update"] }}
path "sys/leases/revoke"     {{ capabilities = ["update"] }}
path "sys/leases/revoke-prefix/{db_mount}/creds/*" {{ capabilities = ["update", "sudo"] }}
path "sys/mounts/{TENANT_BACKUP_PREFIX}*" {{ capabilities = ["create", "update", "read", "delete"] }}
path "sys/policies/acl/{TENANT_BACKUP_PREFIX}*" {{ capabilities = ["delete"] }}
path "auth/token/create/{TENANT_BACKUP_ROLE}" {{ capabilities = ["create", "update"] }}
path "auth/token/create/{SUPPORT_LEASE_ROLE}" {{ capabilities = ["create", "update"] }}
path "auth/token/revoke-accessor" {{ capabilities = ["update"] }}
""".strip()


def _ok(status) -> bool:
    return status in (200, 204)


def tenant_backup_policy(token_accessor: str) -> str:
    """The HCL of every tenant backup key token: the mount named after the
    token's own entity alias (the tenant id), and its own lifetime."""
    mount = TENANT_BACKUP_PREFIX + (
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


def legacy_tenant_policy(mount: str) -> str:
    """The per-tenant policy the server wrote before 2026-12-20, exactly."""
    return "\n".join(
        [
            f'path "{mount}/data/*" '
            '{ capabilities = ["create", "read", "update", "delete", "list"] }',
            f'path "{mount}/metadata/*" {{ capabilities = ["read", "list", "delete"] }}',
            'path "auth/token/renew-self" { capabilities = ["update"] }',
            'path "auth/token/lookup-self" { capabilities = ["read"] }',
        ]
    )


def _is_uuid(text: str) -> bool:
    parts = text.split("-")
    return [len(part) for part in parts] == [8, 4, 4, 4, 12] and all(
        char in "0123456789abcdef" for char in text.replace("-", "")
    )


def _token_accessor(addr: str, root: str):
    """The accessor of OpenBAO's token auth mount (the policy names it)."""
    status, body = _api(addr, "/v1/sys/auth", token=root)
    mounts = (body or {}).get("data") or body or {}
    if status != 200 or not isinstance(mounts.get("token/"), dict):
        return None
    return mounts["token/"].get("accessor")


def _restore_legacy_tenant_policies(addr: str, root: str) -> None:
    """Tokens minted before 2026-12-20 still hold their tenant's own policy.
    While the server could write those, a stolen server token could have
    rewritten one to grant everything; put each back to exactly what it
    should say, and remove any that is not a tenant's."""
    status, body = _api(addr, "/v1/sys/policies/acl?list=true", token=root)
    names = (((body or {}).get("data") or {}).get("keys")) or []
    for name in names if status == 200 else []:
        if not name.startswith(TENANT_BACKUP_PREFIX):
            continue
        if _is_uuid(name[len(TENANT_BACKUP_PREFIX) :]):
            method, payload = "PUT", {"policy": legacy_tenant_policy(name)}
        else:
            method, payload = "DELETE", None
            print(f"WARNING: removed unexpected OpenBAO policy {name}", file=sys.stderr)
        _api(addr, f"/v1/sys/policies/acl/{name}", method, payload, token=root)


# The provisioner policy (scripts/provision_bootstrap.py) granted the same
# policy writes before 2026-12-20; a server that is upgraded keeps it until
# bootstrap runs again, so each start takes the writes away.
PROVISIONER_POLICY = "sysmanage-provisioner"
_POLICY_WRITE_LINE = re.compile(
    r'^path "sys/policies/acl/' + re.escape(TENANT_BACKUP_PREFIX) + r'\*" \{[^}\n]*\}',
    re.MULTILINE,
)
_DELETE_ONLY_LINE = (
    f'path "sys/policies/acl/{TENANT_BACKUP_PREFIX}*" {{ capabilities = ["delete"] }}'
)


def _tighten_provisioner_policy(addr: str, root: str) -> None:
    status, body = _api(addr, f"/v1/sys/policies/acl/{PROVISIONER_POLICY}", token=root)
    text = (((body or {}).get("data") or {}).get("policy")) or ""
    if status != 200 or not text:
        return
    tightened = _POLICY_WRITE_LINE.sub(_DELETE_ONLY_LINE, text)
    if tightened != text:
        _api(
            addr,
            f"/v1/sys/policies/acl/{PROVISIONER_POLICY}",
            "PUT",
            {"policy": tightened},
            token=root,
        )
        print(f"Took policy writes away from the {PROVISIONER_POLICY} policy.")


def _write_tenant_backup_policy(addr: str, root: str) -> bool:
    accessor = _token_accessor(addr, root)
    if not accessor:
        print("WARNING: the token auth mount was not found", file=sys.stderr)
        return False
    status, _ = _api(
        addr,
        f"/v1/sys/policies/acl/{TENANT_BACKUP_POLICY}",
        "PUT",
        {"policy": tenant_backup_policy(accessor)},
        token=root,
    )
    if not _ok(status):
        print(
            f"WARNING: writing the {TENANT_BACKUP_POLICY} policy failed: {status}",
            file=sys.stderr,
        )
        return False
    _tighten_provisioner_policy(addr, root)
    _restore_legacy_tenant_policies(addr, root)
    return True


def _write_roles(addr: str, root: str) -> bool:
    """The token roles the app token mints through (it holds no sudo on
    auth/token/create, which would let it mint any non-root policy)."""
    if not _write_tenant_backup_policy(addr, root):
        return False
    roles = {
        # A tenant's backup key token: the one fixed policy, tied to an
        # entity alias named after the tenant (a UUID: four dashes).
        TENANT_BACKUP_ROLE: {
            "allowed_policies": [TENANT_BACKUP_POLICY],
            "allowed_policies_glob": [],
            "allowed_entity_aliases": ["*-*-*-*-*"],
            "orphan": True,
            "renewable": True,
            "token_period": APP_TOKEN_PERIOD,
            "token_no_default_policy": True,
        },
        # A support grant's lease: an orphan, non-renewable token with the
        # default policy only.  It authenticates nothing; it is the grant's
        # revocable, expiring handle in OpenBAO.
        SUPPORT_LEASE_ROLE: {
            "allowed_policies": ["default"],
            "orphan": True,
            "renewable": False,
        },
    }
    for name, body in roles.items():
        status, _ = _api(addr, f"/v1/auth/token/roles/{name}", "POST", body, token=root)
        if not _ok(status):
            print(
                f"WARNING: writing token role {name} failed: {status}", file=sys.stderr
            )
            return False
    return True


def _stored_app_token(addr: str, root: str, keyfile: str):
    """The app token an earlier run made, renewed, if it still holds the app
    policy and nothing more; else None."""
    try:
        with open(keyfile, encoding="utf-8") as handle:
            token = json.load(handle).get("app_token")
    except (OSError, ValueError):
        return None
    if not token:
        return None
    status, body = _api(
        addr, "/v1/auth/token/lookup", "POST", {"token": token}, token=root
    )
    policies = set(((body or {}).get("data") or {}).get("policies") or [])
    if status != 200 or policies - {"default"} != {APP_POLICY}:
        return None
    _api(addr, "/v1/auth/token/renew", "POST", {"token": token}, token=root)
    return token


def _remember_app_token(keyfile: str, token: str) -> None:
    try:
        with open(keyfile, encoding="utf-8") as handle:
            material = json.load(handle)
    except (OSError, ValueError):
        material = {}
    material["app_token"] = token
    _write_keyfile(keyfile, material)


def ensure_app_token(
    addr: str,
    root: str,
    keyfile=None,
    kv_mount: str = "secret",
    db_mount: str = "database",
):
    """Write the app policy and token roles, and return the server's
    least-privilege token (the stored one, renewed, or a new one, kept in
    ``keyfile``).  None when OpenBAO refused any step: the caller decides
    what to fall back to and says so."""
    status, _ = _api(
        addr,
        f"/v1/sys/policies/acl/{APP_POLICY}",
        "PUT",
        {"policy": app_policy(kv_mount, db_mount)},
        token=root,
    )
    if not _ok(status) or not _write_roles(addr, root):
        print(
            f"WARNING: writing the {APP_POLICY} policy failed: {status}",
            file=sys.stderr,
        )
        return None
    token = _stored_app_token(addr, root, keyfile) if keyfile else None
    if token:
        return token
    status, body = _api(
        addr,
        "/v1/auth/token/create",
        "POST",
        {
            "policies": [APP_POLICY],
            "period": APP_TOKEN_PERIOD,
            "renewable": True,
            "no_parent": True,
            "display_name": "sysmanage-server",
        },
        token=root,
    )
    token = ((body or {}).get("auth") or {}).get("client_token")
    if not _ok(status) or not token:
        print(f"WARNING: issuing the app token failed: {status}", file=sys.stderr)
        return None
    if keyfile:
        _remember_app_token(keyfile, token)
    print(f"Issued the least-privilege OpenBAO app token ({APP_POLICY}).")
    return token


def _deliver_app_token(args, root) -> None:
    """Write the app token file: the least-privilege token, or (only when
    asked with --root-app-token, or when it could not be made) the root."""
    token = None
    if not args.root_app_token:
        token = ensure_app_token(
            args.addr, root, args.keyfile, args.kv_mount, args.db_mount
        )
        if not token:
            print(
                "WARNING: the least-privilege app token could not be made; the "
                "server gets the ROOT token until the next OpenBAO start.  "
                "Check the messages above.",
                file=sys.stderr,
            )
    else:
        # The escape hatch still gets the fixed tenant policy and roles.
        _write_roles(args.addr, root)
    _write_app_token(args.app_token_file, args.app_token_owner, token or root)


def _ensure_kv_mount(addr: str, token: str, mount: str) -> bool:
    """Enable a kv-v2 secrets engine at ``mount`` unless one is there.

    The app stores secrets under ``<mount>/data/...`` and tenant provisioning
    writes there too; a fresh non-dev OpenBAO has no ``secret/`` mount, so
    without this every write fails with "no handler for route".
    """
    status, mounts = _api(addr, "/v1/sys/mounts", token=token)
    if status != 200 or mounts is None:
        print(f"ERROR: listing secrets engines failed: {status}", file=sys.stderr)
        return False
    existing = (mounts.get("data") or mounts).get(f"{mount}/")
    if existing:
        version = (existing.get("options") or {}).get("version")
        if existing.get("type") != "kv" or version != "2":
            print(
                f"WARNING: '{mount}/' is mounted as {existing.get('type')} "
                f"(version {version}), not kv-v2; leaving it alone",
                file=sys.stderr,
            )
        return True
    status, _ = _api(
        addr,
        f"/v1/sys/mounts/{mount}",
        "POST",
        {"type": "kv", "options": {"version": "2"}},
        token=token,
    )
    if status not in (200, 204):
        print(f"ERROR: enabling kv-v2 at '{mount}/' failed: {status}", file=sys.stderr)
        return False
    print(f"Enabled kv-v2 secrets engine at '{mount}/'.")
    return True


def _auto_unseal(seal: dict) -> bool:
    """True when OpenBAO unseals itself (a transit or KMS ``seal`` stanza)."""
    return bool(seal.get("recovery_seal")) or seal.get("type", "shamir") != "shamir"


def _wait_unsealed(addr: str, seconds: float, delay: float = 1.0) -> bool:
    """Poll seal-status until OpenBAO reports unsealed, for up to ``seconds``."""
    deadline = time.monotonic() + seconds
    while True:
        _, body = _api(addr, "/v1/sys/seal-status")
        if body is not None and not body.get("sealed", True):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(delay)


def _initialize(addr: str, keyfile: str, auto: bool) -> int:
    """Initialize OpenBAO once and write its material to ``keyfile``."""
    if auto:
        print("Initializing OpenBAO (auto-unseal seal, 1 recovery key share)...")
        payload = {"recovery_shares": 1, "recovery_threshold": 1}
    else:
        print("Initializing OpenBAO (single-node appliance, 1 key share)...")
        payload = {"secret_shares": 1, "secret_threshold": 1}
    status, init = _api(addr, "/v1/sys/init", "PUT", payload)
    if status != 200 or init is None:
        print(f"ERROR: init failed: {status}", file=sys.stderr)
        return 1
    material = {"root_token": init.get("root_token")}
    if auto:
        material["recovery_keys"] = (
            init.get("recovery_keys_base64") or init.get("recovery_keys") or []
        )
    else:
        material["unseal_keys"] = init.get("keys_base64") or init.get("keys") or []
    _write_keyfile(keyfile, material)
    print(f"OpenBAO initialized; material written to {keyfile} (0600).")
    return 0


def _seal_unreachable(seal_type: str) -> int:
    print(
        f"ERROR: OpenBAO uses an auto-unseal seal ({seal_type}) and is still sealed "
        f"after {AUTO_UNSEAL_WAIT_SECONDS}s.\n"
        "  The seal could not reach its key service.  Check the seal stanza in\n"
        "  openbao.hcl (address, key name, credentials) and that the key service\n"
        "  is up and reachable from this host, then restart OpenBAO.",
        file=sys.stderr,
    )
    return 1


def _ensure_unsealed(addr: str, keyfile: str) -> int:
    """Initialize (once) + unseal OpenBAO.  Returns 0 on success."""
    status, seal = _api(addr, "/v1/sys/seal-status")
    if status != 200 or seal is None:
        print(f"ERROR: unexpected seal-status response: {status}", file=sys.stderr)
        return 1

    if seal.get("initialized") and not seal.get("sealed"):
        print("OpenBAO already initialized and unsealed.")
        return 0

    auto = _auto_unseal(seal)
    if not seal.get("initialized"):
        rc = _initialize(addr, keyfile, auto)
        if rc != 0:
            return rc

    if auto:
        # The seal unseals OpenBAO by itself; never submit a key.
        if _wait_unsealed(addr, AUTO_UNSEAL_WAIT_SECONDS):
            print(f"OpenBAO unsealed by its {seal.get('type')} seal.")
            return 0
        return _seal_unreachable(seal.get("type", "auto-unseal"))

    if not os.path.exists(keyfile):
        print(
            f"ERROR: OpenBAO is sealed but no key material at {keyfile}",
            file=sys.stderr,
        )
        return 1
    with open(keyfile, encoding="utf-8") as handle:
        material = json.load(handle)
    if _unseal(addr, material.get("unseal_keys", [])):
        print("OpenBAO unsealed.")
        return 0
    print("ERROR: unseal failed", file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize + unseal OpenBAO.")
    parser.add_argument("--addr", default=os.environ.get("BAO_ADDR", DEFAULT_ADDR))
    parser.add_argument("--keyfile", default=DEFAULT_KEYFILE)
    parser.add_argument(
        "--app-token-file",
        default=None,
        help="Write an app-readable token here so the service can auth to OpenBAO.",
    )
    parser.add_argument(
        "--app-token-owner",
        default=None,
        help="chown the app token file to this user/group (e.g. 'sysmanage').",
    )
    parser.add_argument(
        "--kv-mount",
        default="secret",
        help="Ensure a kv-v2 secrets engine at this path (vault.mount_path).",
    )
    parser.add_argument(
        "--db-mount",
        default="database",
        help="The database secrets engine's path (vault.database_mount_path).",
    )
    parser.add_argument(
        "--root-app-token",
        action="store_true",
        help="Give the server the ROOT token instead of its least-privilege "
        "token (escape hatch; not recommended).",
    )
    args = parser.parse_args()

    if not _wait_for_listener(args.addr):
        print(
            f"ERROR: OpenBAO listener at {args.addr} did not come up", file=sys.stderr
        )
        return 1

    rc = _ensure_unsealed(args.addr, args.keyfile)
    if rc != 0:
        return rc

    # Best-effort: OpenBAO is unsealed either way, and failing this unit would
    # hold the server down over a mount the operator can add by hand.
    token = _root_token(args.keyfile)
    if token:
        _ensure_kv_mount(args.addr, token, args.kv_mount)

    # Deliver the app token (idempotent) once OpenBAO is unsealed.
    if args.app_token_file:
        if token:
            _deliver_app_token(args, token)
        else:
            print(
                f"WARNING: no root token in {args.keyfile}; app token not written",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
