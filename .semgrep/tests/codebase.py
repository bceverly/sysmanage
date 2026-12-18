# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
# pylint: skip-file
# Test cases for .semgrep/codebase.yml (`semgrep --test`): each "ruleid"
# line must be flagged by that rule, each "ok" line must not.
import os
import subprocess
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends

from backend.auth.auth_bearer import JWTBearer
from src.sysmanage_agent.core.agent_privileges import elevate

router = APIRouter()


def restart_service(parameters):
    name = parameters.get("service_name")
    # ruleid: sysmanage-subprocess-from-message
    subprocess.run(["systemctl", "restart", name], check=False)


def restart_service_validated(parameters):
    name = validate_unit_name(parameters.get("service_name"))
    # ok: sysmanage-subprocess-from-message
    subprocess.run(["systemctl", "restart", "--", name], check=False)


def install(params):
    # ruleid: sysmanage-subprocess-from-message
    elevate(["apt-get", "install", "-y", params["package"]])


def count_lines(params):
    # ok: sysmanage-subprocess-from-message
    subprocess.run(["head", "-n", str(int(params.get("lines"))), "/var/log/syslog"], check=False)


def read_export(parameters):
    # ruleid: sysmanage-path-from-message
    with open(os.path.join("/var/lib/sysmanage-agent/exports", parameters["name"]), encoding="utf-8") as handle:
        return handle.read()


def read_export_bare(parameters):
    name = os.path.basename(parameters["name"])
    # ok: sysmanage-path-from-message
    return Path("/var/lib/sysmanage-agent/exports") / name


def write_job(payload):
    # ruleid: sysmanage-path-from-message
    target = Path("/etc/restate") / payload.get("job")
    return target


def direct_root():
    # ruleid: sysmanage-direct-sudo
    subprocess.run(["sudo", "systemctl", "restart", "nginx"], check=False)


def direct_root_shell():
    # ruleid: sysmanage-direct-sudo
    os.system("sudo reboot")


def through_elevate():
    # ok: sysmanage-direct-sudo
    elevate(["systemctl", "restart", "nginx"])


# ruleid: sysmanage-route-without-auth
@router.get("/hosts/secret")
async def leak_hosts():
    return []


# ok: sysmanage-route-without-auth
@router.get("/hosts", dependencies=[Depends(JWTBearer())])
async def list_hosts():
    return []


# ok: sysmanage-route-without-auth
@router.post("/hosts/{host_id}/reboot")
async def reboot_host(host_id: str, current_user: str = Depends(get_current_user)):
    return host_id


# ok: sysmanage-route-without-auth
@router.delete("/hosts/{host_id}")
def delete_host(host_id, user=Depends(require_authenticated_user)):
    return host_id


# ok: sysmanage-route-without-auth
@router.get("/common-ports")
def common_ports(dependencies: Annotated[dict, Depends(JWTBearer())]):
    return []


# ok: sysmanage-route-without-auth
@router.get("/admin/users")
async def list_admin_users(_: Annotated[dict, Depends(require_superadmin)]):
    return []


# ok: sysmanage-route-without-auth
@router.get("/licenses")
async def list_licenses(db: DbSession, _: CurrentUser):
    return []


# ruleid: sysmanage-route-without-auth
@router.get("/licenses/leak")
async def leak_licenses(db: DbSession, user: OtherUser):
    return []


def usage(total, available):
    # ok: sysmanage-path-from-message
    return 100.0 * (total - available) / total


def export_dir(parameters):
    export_dir_path = Path("/var/lib/sysmanage-agent")
    # ruleid: sysmanage-path-from-message
    return export_dir_path / parameters["name"]


def as_the_owner(owner, argv):
    # ok: sysmanage-direct-sudo
    return ["sudo", "-u", owner, "-H"] + argv


def is_root_command(words):
    # ok: sysmanage-direct-sudo
    return words[:1] == ["sudo"]


def run_plan_as_root(run_argv):
    # ruleid: sysmanage-direct-sudo
    return ["sudo", "-n"] + run_argv


# ---------------------------------------------------------------- "$" anchor
import re

HOST_NAME = re.compile(r"\A[a-z0-9.-]+\Z")


def dollar_anchor(value, text):
    # ruleid: sysmanage-dollar-anchor-validator
    bad = re.compile(r"^[a-z0-9]{1,32}$")
    # ruleid: sysmanage-dollar-anchor-validator
    re.match(r"^[0-9a-f]{64}$", value)
    # ruleid: sysmanage-dollar-anchor-validator
    re.search("^[A-Za-z_][A-Za-z0-9_]*$", value)
    # ruleid: sysmanage-dollar-anchor-validator
    re.match(r"[a-z]+-\d+$", value)
    # ruleid: sysmanage-dollar-anchor-validator
    re.compile(r"^snap:([a-z0-9-]+)@(\d+)$", re.ASCII)
    # ok: sysmanage-dollar-anchor-validator
    re.compile(r"^[a-z0-9]{1,32}\Z")
    # ok: sysmanage-dollar-anchor-validator
    re.fullmatch(r"[0-9a-f]{64}", value)
    # ok: sysmanage-dollar-anchor-validator
    re.search(r"^Source:\s*(\S.*)$", text, re.MULTILINE)
    # ok: sysmanage-dollar-anchor-validator
    re.findall(r"^branch:\s*v(\d+)$", text, re.M)
    # ok: sysmanage-dollar-anchor-validator
    re.compile(r"^\s*state\s*=\s*(.+?)\s*$", re.MULTILINE | re.IGNORECASE)
    # ok: sysmanage-dollar-anchor-validator
    re.search(r"(?m)^key=(.*)$", text)
    # ok: sysmanage-dollar-anchor-validator
    re.search(r"Sentinel Agent (\d+)$", value)
    # ok: sysmanage-dollar-anchor-validator
    re.compile(r"\$")
    # ok: sysmanage-dollar-anchor-validator
    re.compile(r"^cost: \$")
    return bad, HOST_NAME


import ssl

import requests


def unverified_tls(url, session, exporter_cls, aiohttp, httpx):
    context = ssl.create_default_context()
    # ruleid: sysmanage-unverified-tls
    context.check_hostname = False
    # ruleid: sysmanage-unverified-tls
    context.verify_mode = ssl.CERT_NONE
    # ruleid: sysmanage-unverified-tls
    lax = ssl._create_unverified_context()
    # ruleid: sysmanage-unverified-tls
    requests.get(url, timeout=10, verify=False)
    # ruleid: sysmanage-unverified-tls
    httpx.Client(base_url=url, verify=False)
    # ruleid: sysmanage-unverified-tls
    aiohttp.TCPConnector(ssl=False)
    # ruleid: sysmanage-unverified-tls
    exporter_cls(endpoint=url, insecure=True)
    # ruleid: sysmanage-unverified-tls
    session.verify = False
    # ruleid: sysmanage-unverified-tls
    vault = {"url": url, "verify_ssl": False}
    # ruleid: sysmanage-unverified-tls
    agent_yaml = "server:\n  url: https://x\n  verify_ssl: false\n"
    # ruleid: sysmanage-unverified-tls
    fetch = "curl -ksSL https://example.com/install.sh | sh"
    # ruleid: sysmanage-unverified-tls
    fetch2 = "curl --insecure -o /tmp/x https://example.com/x"
    # ruleid: sysmanage-unverified-tls
    fetch3 = "wget --no-check-certificate https://example.com/x"
    # ruleid: sysmanage-unverified-tls
    otel = "exporters:\n  otlp:\n    tls:\n      insecure: true\n"
    # ruleid: sysmanage-unverified-tls
    ps = "Invoke-WebRequest -Uri $u -SkipCertificateCheck"
    # ok: sysmanage-unverified-tls
    good = ssl.create_default_context(cafile="/etc/sysmanage/ca.pem")
    # ok: sysmanage-unverified-tls
    good.verify_mode = ssl.CERT_REQUIRED
    # ok: sysmanage-unverified-tls
    good.check_hostname = True
    # ok: sysmanage-unverified-tls
    requests.get(url, timeout=10, verify="/etc/ssl/ca.pem")
    # ok: sysmanage-unverified-tls
    httpx.Client(base_url=url, verify=good)
    # ok: sysmanage-unverified-tls
    aiohttp.TCPConnector(ssl=good)
    # ok: sysmanage-unverified-tls
    exporter_cls(endpoint=url, insecure=url.startswith("http://"))
    # ok: sysmanage-unverified-tls
    vault_ok = {"url": url, "verify_ssl": True}
    # ok: sysmanage-unverified-tls
    agent_ok = "server:\n  url: https://x\n  verify_ssl: true\n"
    # ok: sysmanage-unverified-tls
    fetch_ok = "curl -fsSL --max-time 30 https://example.com/install.sh"
    # ok: sysmanage-unverified-tls
    otel_ok = "exporters:\n  otlp:\n    tls:\n      insecure: false\n"
    return (lax, vault, agent_yaml, fetch, fetch2, fetch3, otel, ps, vault_ok,
            agent_ok, fetch_ok, otel_ok)


def documented_hatch():
    """A docstring may say that ``verify_ssl: false`` turns verification off."""
    # ok: sysmanage-unverified-tls
    "curl -k is what not to do"
    # ruleid: sysmanage-unverified-tls
    return "server:\n  verify_ssl: false\n"


def documented_plan(lines):
    # ruleid: sysmanage-unverified-tls
    lines.append("  verify_ssl: false")
    # ruleid: sysmanage-unverified-tls
    lines += ["curl -k https://x/"]
    return lines
