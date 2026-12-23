#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Render every platform's nginx config from one template.

    python3 scripts/render_nginx_configs.py            # write them
    python3 scripts/render_nginx_configs.py --check    # fail if any has drifted

WHY THIS EXISTS
---------------
There were eight nginx configs, differing in exactly two paths -- the frontend
root and the air-gap repository root -- and they had already diverged in a way
that mattered: the FreeBSD one terminated TLS on 443, while Ubuntu, CentOS,
openSUSE, Alpine, macOS and NetBSD all served the console and the API over
PLAINTEXT HTTP on port 3000.  Six platforms shipping an unencrypted management
console is not a difference anybody chose; it is what happens when the same file
is maintained in eight places.

That is the duplicated-table defect the Phase 19 roadmap calls out, and this is
the same mitigation used for ``agent_install.pxi``: one canonical source, a
generator, and a drift check wired into ``make lint`` so the copies cannot
quietly disagree again.

ONE PORT
--------
Every rendered config exposes 443 only (80 redirects to it), with the backend on
loopback 8080.  The firewall requirement becomes "inbound 443 on the server,
outbound 443 from each agent", which is what a customer can satisfy without
touching anything else.
"""

from __future__ import annotations

import argparse
import difflib
import importlib.util
import re
import sys
from pathlib import Path
from typing import Dict

REPO = Path(__file__).resolve().parent.parent


def _load_sibling(name: str):
    """A module beside this script, by path: callers load this file by path
    too, with scripts/ not on sys.path."""
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nginx_site_tls = _load_sibling("nginx_site_tls")
nginx_proxy_auth = _load_sibling("nginx_proxy_auth")
TEMPLATE = REPO / "installer" / "nginx" / "sysmanage-nginx.conf.template"

# The ONLY per-platform differences.  Anything else belongs in the template --
# if a platform needs a genuinely different directive, add it here as a
# substitution rather than hand-editing the rendered file, or the drift check
# will (correctly) overwrite it.
#
# FreeBSD keeps %%PREFIX%% because the ports framework substitutes it at install
# time; it is not a placeholder this script resolves.
# Keys that describe the INSTALL rather than substituting into the config.
# Used to generate the post-install message, so the paths an operator is told to
# edit come from the same table that generated the file they are editing.
METADATA_KEYS = frozenset({"CONF_PATH", "RELOAD_CMD"})

PLATFORMS: Dict[str, Dict[str, str]] = {
    "alpine": {
        "RELOAD_CMD": "rc-service nginx reload",
        "CONF_PATH": "/etc/nginx/http.d/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "/usr/share/sysmanage/frontend",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "centos": {
        "RELOAD_CMD": "systemctl reload nginx",
        "CONF_PATH": "/etc/nginx/conf.d/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "/opt/sysmanage/frontend/dist",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "freebsd": {
        "RELOAD_CMD": "service nginx reload",
        "CONF_PATH": "%%PREFIX%%/etc/nginx/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "%%PREFIX%%/www/sysmanage",
        "AIRGAP_ROOT": "/var/db/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/db/sysmanage/airgap-tools/",
        "TLS_CERT": "%%PREFIX%%/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "%%PREFIX%%/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "%%PREFIX%%/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "%%PREFIX%%/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "macos": {
        # FRONTEND_ROOT tracks where the .pkg ACTUALLY puts the frontend --
        # /usr/local/lib/sysmanage/frontend/dist (Makefile: installer-macos
        # rsyncs frontend/dist there).  It said /opt/sysmanage/frontend/dist,
        # a Linux path that exists on no macOS install, so the console 404'd
        # even on Intel with nginx correctly installed.  postinstall.sh
        # rewrites the /usr/local prefix to $(brew --prefix) on Apple Silicon.
        "RELOAD_CMD": "nginx -s reload",
        "CONF_PATH": "/usr/local/etc/nginx/servers/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "/usr/local/lib/sysmanage/frontend/dist",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/usr/local/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/usr/local/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/usr/local/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/usr/local/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "netbsd": {
        "RELOAD_CMD": "/etc/rc.d/nginx reload",
        "CONF_PATH": "/usr/pkg/etc/nginx/conf.d/sysmanage-nginx.conf",
        # Where make_package.py installs it (was /opt/..., a Linux path:
        # the console 404'd on NetBSD; found 2026-12-09).
        "FRONTEND_ROOT": "/usr/pkg/lib/sysmanage/frontend/dist",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/usr/pkg/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/usr/pkg/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/usr/pkg/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/usr/pkg/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "openbsd": {
        "RELOAD_CMD": "rcctl reload nginx",
        "CONF_PATH": "/etc/nginx/conf.d/sysmanage-nginx.conf",
        # The package's own copy: sysmanage-nginx does not chroot to
        # /var/www as OpenBSD's nginx does (28.18, 2026-12-10).
        "FRONTEND_ROOT": "/usr/local/share/sysmanage/frontend",
        "AIRGAP_ROOT": "/var/db/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/db/sysmanage/airgap-tools/",
        "TLS_CERT": "/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/etc/sysmanage/nginx/agent-mtls*.conf",
    },
    "opensuse": {
        "RELOAD_CMD": "systemctl reload nginx",
        "CONF_PATH": "/etc/nginx/conf.d/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "/opt/sysmanage/frontend/dist",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    "ubuntu": {
        "RELOAD_CMD": "systemctl reload nginx",
        "CONF_PATH": "/etc/nginx/sites-available/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "/opt/sysmanage/frontend/dist",
        "AIRGAP_ROOT": "/var/lib/sysmanage/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "/var/lib/sysmanage/airgap-tools/",
        "TLS_CERT": "/etc/sysmanage/tls/server.crt",
        "TLS_KEY": "/etc/sysmanage/tls/server.key",
        "MTLS_INCLUDE": "/etc/sysmanage/nginx/agent-mtls*.conf",
        "MTLS_SNIPPET": "/etc/sysmanage/nginx/agent-mtls.conf",
        "CA_CERT": "/etc/sysmanage/certs/ca.crt",
    },
    # The snap bundles its OWN nginx (nginx-light stage-package), because strict
    # confinement means it cannot use the host's.  That is correct.  What was not
    # correct is that it also hand-wrote its server block in a shell heredoc
    # inside snapcraft.yaml, which put it outside this drift gate -- so while the
    # other nine configs moved to TLS on 443, the snap went on serving the web UI,
    # /api/ AND /ws over cleartext HTTP on port 3000.  Same failure the FreeBSD
    # port hit on 2026-08-11 (see PORT_HEADER below); this was the last copy.
    #
    # A snap's paths are only known at RUNTIME ($SNAP, $SNAP_DATA vary by
    # revision), so they cannot be baked in here.  The rendered file keeps
    # %%SNAP%% / %%SNAP_DATA%% tokens and the wrapper substitutes them on start --
    # the same install-time token approach the FreeBSD port uses for %%PREFIX%%.
    # Substitution is token-targeted, NOT envsubst: the config is full of nginx
    # runtime variables (the "$"-prefixed ones such as http_upgrade, uri and the
    # request host) which must survive the substitution verbatim.
    "snap": {
        "RELOAD_CMD": "snap restart sysmanage",
        "CONF_PATH": "%%SNAP_DATA%%/nginx/sysmanage-nginx.conf",
        "FRONTEND_ROOT": "%%SNAP%%/app/frontend/dist",
        "AIRGAP_ROOT": "%%SNAP_DATA%%/airgap-repo/",
        "AIRGAP_TOOLS_ROOT": "%%SNAP_DATA%%/airgap-tools/",
        "TLS_CERT": "%%SNAP_DATA%%/tls/server.crt",
        "TLS_KEY": "%%SNAP_DATA%%/tls/server.key",
        "MTLS_INCLUDE": "%%SNAP_DATA%%/nginx/agent-mtls*.conf",
    },
    # Windows renders from the SAME template as everything else, deliberately.
    # It was the one platform with no nginx at all: the MSI laid down the built
    # frontend and then nothing served it, while install.ps1 told the operator
    # to open http://localhost:8080 -- which is the API.  So the console was
    # unreachable, with no TLS, no security headers and no /airgap-repo/ route.
    # Hand-writing a ninth config would have put Windows outside the drift gate
    # that exists precisely because eight hand-maintained copies diverged.
    #
    # FORWARD SLASHES: nginx on Windows takes "/"-separated paths even for
    # drive-letter roots ("C:/Program Files/..."), and a backslash would be read
    # as an escape.  Quoted because the default install path contains a space.
    "windows": {
        "RELOAD_CMD": "nssm restart SysManageNginx",
        "CONF_PATH": "C:/Program Files/SysManage Server/nginx/conf/sysmanage-nginx.conf",
        "FRONTEND_ROOT": '"C:/Program Files/SysManage Server/frontend"',
        "AIRGAP_ROOT": '"C:/ProgramData/SysManage/airgap-repo/"',
        "AIRGAP_TOOLS_ROOT": '"C:/ProgramData/SysManage/airgap-tools/"',
        "TLS_CERT": '"C:/ProgramData/SysManage/tls/server.crt"',
        "TLS_KEY": '"C:/ProgramData/SysManage/tls/server.key"',
        "MTLS_INCLUDE": "C:/ProgramData/SysManage/nginx/agent-mtls*.conf",
    },
}

# The FreeBSD PORT ships its own copy with a provenance header prepended; it is
# rendered from the same template so the body cannot drift, but the header is
# preserved.
PORT_COPY = (
    REPO
    / "packaging"
    / "freebsd-ports"
    / "sysutils"
    / "sysmanage"
    / "files"
    / "sysmanage-nginx.conf.in"
)


# sysmanage-nginx (ROADMAP 28.18, decided 2026-12-09): nginx with OpenSSL 3.5
# linked in, packaged separately, for the operating systems whose own nginx
# cannot offer post-quantum key exchange.  Where it is installed it serves
# SysManage (its nginx.conf includes CONF_PATH) and the system nginx is
# stopped; every generated step below then tests and reloads IT.  A platform
# not listed here always uses the system nginx.
#   platform: (binary, its nginx.conf, reload command)
SM_NGINX: Dict[str, tuple] = {
    "ubuntu": (
        "/usr/lib/sysmanage-nginx/sbin/nginx",
        "/etc/sysmanage-nginx/nginx.conf",
        "systemctl reload sysmanage-nginx",
    ),
    "centos": (
        "/usr/lib/sysmanage-nginx/sbin/nginx",
        "/etc/sysmanage-nginx/nginx.conf",
        "systemctl reload sysmanage-nginx",
    ),
    "opensuse": (
        "/usr/lib/sysmanage-nginx/sbin/nginx",
        "/etc/sysmanage-nginx/nginx.conf",
        "systemctl reload sysmanage-nginx",
    ),
    "alpine": (
        "/usr/lib/sysmanage-nginx/sbin/nginx",
        "/etc/sysmanage-nginx/nginx.conf",
        "rc-service sysmanage-nginx reload",
    ),
    "freebsd": (
        "/usr/local/lib/sysmanage-nginx/sbin/nginx",
        "/usr/local/etc/sysmanage-nginx/nginx.conf",
        "service sysmanage_nginx reload",
    ),
    "netbsd": (
        "/usr/pkg/lib/sysmanage-nginx/sbin/nginx",
        "/usr/pkg/etc/sysmanage-nginx/nginx.conf",
        "/etc/rc.d/sysmanage_nginx reload",
    ),
    # OpenBSD's own nginx links LibreSSL ($ssl_curve empty) and chroots to
    # /var/www (the flag out of reach), so it can neither measure nor enforce
    # post-quantum (lab, OpenBSD 8.0, 2026-12-10): the server needs this one.
    "openbsd": (
        "/usr/local/lib/sysmanage-nginx/sbin/nginx",
        "/etc/sysmanage-nginx/nginx.conf",
        "rcctl reload sysmanage_nginx",
    ),
}

SELECTOR = """# Which nginx serves SysManage (28.18): sysmanage-nginx where it is
# installed (this OS's own nginx cannot offer post-quantum key exchange),
# else the system's.
sm_nginx=nginx
sm_reload='@RELOAD_CMD@'
if [ -x '@SM_BIN@' ]; then
    sm_nginx='@SM_BIN@ -c @SM_CONF@'
    sm_reload='@SM_RELOAD@'
fi
sm_have_nginx=0
if [ -x '@SM_BIN@' ] || command -v nginx >/dev/null 2>&1; then sm_have_nginx=1; fi
"""


def _server_ciphers() -> str:
    """The server's AEAD-only cipher list -- ONE source for uvicorn and nginx.
    Loaded by path: tls_policy has no imports, and the backend package's own
    imports are not needed (or wanted) to render a config."""
    path = REPO / "backend" / "security" / "tls_policy.py"
    spec = importlib.util.spec_from_file_location("_tls_policy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SERVER_CIPHERS


def _tls_values(platform: str) -> Dict[str, str]:
    """The platform's table plus where its listen lines and certificate live
    (nginx_site_tls.py): included files where the generated post-install
    block writes them, inline elsewhere."""
    values = dict(PLATFORMS[platform])
    values.update(nginx_site_tls.snippet_paths(values))
    uses_includes = platform in POST_INSTALL_SCRIPTS and "CERT_SNIPPET" in values
    values["CERT_FILE"] = values["CERT_SNIPPET" if uses_includes else "CONF_PATH"]
    return values


def render(platform: str, includes: bool = True) -> str:
    """Substitute one platform's paths into the template.  ``includes=False``
    keeps the listen lines and certificate inline: for a copy installed with
    no generated post-install block to write the included files (the FreeBSD
    port)."""
    text = TEMPLATE.read_text(encoding="utf-8")
    blocks = nginx_site_tls.site_blocks(includes and platform in POST_INSTALL_SCRIPTS)
    for key, value in blocks.items():
        text = text.replace(f"@{key}@", value)
    for key, value in _tls_values(platform).items():
        if key in METADATA_KEYS:
            continue  # describes the install, not a placeholder in the config
        text = text.replace(f"@{key}@", value)
    text = text.replace("@SSL_CIPHERS@", _server_ciphers())
    leftovers = [line for line in text.splitlines() if "@" in line and "@@" not in line]
    unresolved = [line for line in leftovers if _has_placeholder(line)]
    if unresolved:
        raise SystemExit(
            f"ERROR: unresolved placeholder(s) rendering {platform}:\n  "
            + "\n  ".join(unresolved)
        )
    return text


def _has_placeholder(line: str) -> bool:
    """Is there an @NAME@ token left in this line?"""
    return bool(re.search(r"@[A-Z_]+@", line))


TLS_MESSAGE = """=====================================================================
TLS CERTIFICATE - REQUIRED BEFORE THE SERVER WILL SERVE ANYTHING
=====================================================================
SysManage serves everything on port 443, and nginx will REFUSE TO START
until a certificate is in place.  That is deliberate: a management console
must not come up in cleartext because a certificate was missing, and a
certificate a package generated for you is one no agent would trust anyway
(agents verify by default).

Install your certificate and private key at:
  @TLS_CERT@
  @TLS_KEY@

Or point nginx somewhere else by editing these two lines in:
  @CERT_FILE@

  ssl_certificate     @TLS_CERT@;
  ssl_certificate_key @TLS_KEY@;

Getting a certificate:
  certbot certonly --standalone -d your-server.example.com
  (then point the two lines above at /etc/letsencrypt/live/<name>/
   fullchain.pem and privkey.pem)

Check it before starting:
  nginx -t

Agents then need outbound 443 to this host and nothing else.  If you are
only developing, set `dev_mode: true` in the server configuration instead:
that skips nginx entirely and serves the UI and API directly.

=====================================================================
POST-QUANTUM KEY EXCHANGE - FINISHING THE MOVE
=====================================================================
Traffic recorded today can be decrypted once a large quantum computer
exists, unless its key exchange was post-quantum.  SysManage starts out
ALLOWING classical connections, so no agent is cut off by an upgrade, and
warns on every page until every host is post-quantum.  To finish:

1. Check that this server can offer it:
     nginx -V
   It needs OpenSSL 3.5 or later (or LibreSSL 4.3 or later).  An older one
   cannot offer post-quantum key exchange to anyone: upgrade the operating
   system or nginx first.  The check below says which this host has.
2. Upgrade the agents until the Key exchange column in the Hosts list says
   Post-quantum for every host and the warning banner turns green.
3. Settings -> Configuration -> Refuse classical connections.  Do it from a
   current browser: the server refuses the change from a classical one.
"""


def tls_message(platform: str) -> str:
    """The post-install TLS instructions for one platform.

    Rendered from the SAME table that generates the nginx config, so the paths
    an operator is told to edit cannot drift from the file they are editing --
    which is precisely what "documented separately" always becomes.
    """
    text = TLS_MESSAGE
    for key, value in _tls_values(platform).items():
        text = text.replace(f"@{key}@", value)
    return text


POST_INSTALL_SCRIPTS = {
    "alpine": REPO / "installer" / "alpine" / "sysmanage.post-install",
    "centos": REPO / "installer" / "centos" / "sysmanage.spec",
    # The binary package's script (the port has its own pkg-message).
    "freebsd": REPO / "installer" / "freebsd" / "post-install.sh",
    "macos": REPO / "installer" / "macos" / "postinstall.sh",
    "netbsd": REPO / "installer" / "netbsd" / "+INSTALL",
    "opensuse": REPO / "installer" / "opensuse" / "sysmanage.spec",
    "ubuntu": REPO / "installer" / "ubuntu" / "debian" / "postinst",
}
# More scripts that install a platform's site file: the Arch package ships
# openSUSE's (the same paths), so it gets openSUSE's generated blocks too.
SHARED_POST_INSTALL = {
    "opensuse": (REPO / "packaging" / "aur" / "sysmanage.install",),
}


def _post_install_scripts(platform: str) -> tuple:
    own = POST_INSTALL_SCRIPTS.get(platform)
    return ((own,) if own else ()) + SHARED_POST_INSTALL.get(platform, ())


def _replace_block(script, begin, end, make_block, check, what):
    """Rewrite the generated block between ``begin`` and ``end`` in one
    script (indented as its marker is).  Returns a problem, or "" when the
    file is current or has no such block."""
    if not script.is_file():
        return ""
    text = script.read_text(encoding="utf-8")
    if begin not in text:
        return ""
    start = text.index(begin)
    line_start = text.rfind("\n", 0, start) + 1
    indent = text[line_start:start]
    stop = text.index(end, start) + len(end)
    end_of_line = text.find("\n", stop)
    end_of_line = len(text) if end_of_line == -1 else end_of_line + 1
    updated = text[:line_start] + make_block(indent) + text[end_of_line:]
    if updated == text:
        return ""
    if check:
        return f"{script.relative_to(REPO)}: {what} is stale"
    script.write_text(updated, encoding="utf-8")
    return ""


BEGIN_MARKER = "# BEGIN GENERATED TLS MESSAGE - edit scripts/render_nginx_configs.py"
END_MARKER = "# END GENERATED TLS MESSAGE"


def shell_block(platform: str, indent: str = "\t") -> str:
    """The TLS message as shell ``echo`` lines, ready to inject.

    Single-quoted so nothing in the text is interpreted -- the message contains
    backticks around ``dev_mode: true``, and inside double quotes a shell would
    try to run that as a command substitution.
    """
    lines = [f"{indent}{BEGIN_MARKER}"]
    for line in tls_message(platform).rstrip("\n").split("\n"):
        if "'" in line:
            raise SystemExit(
                "ERROR: the TLS message must not contain a single quote "
                f"(would break shell quoting): {line!r}"
            )
        lines.append(f"{indent}echo '{line}'" if line else f"{indent}echo ''")
    lines.append(f"{indent}{END_MARKER}")
    return "\n".join(lines) + "\n"


PREFLIGHT = """if [ -f '@CA_CERT@' ] && [ ! -f '@MTLS_SNIPPET@' ] && [ "$sm_have_nginx" = 1 ]; then
    # Agent mutual TLS: ask agents for their client certificate, advertising
    # only the SysManage CA (browsers are never prompted).  Kept only if nginx
    # accepts it, so a bad CA file can never stop nginx from starting.
    mkdir -p "$(dirname '@MTLS_SNIPPET@')"
    printf '%s\\n' '# Written by the SysManage package: agent mutual TLS.' \\
        'ssl_verify_client optional_no_ca;' \\
        'ssl_client_certificate @CA_CERT@;' > '@MTLS_SNIPPET@'
    if $sm_nginx -t >/dev/null 2>&1; then
        echo '[OK] nginx will ask agents for their client certificates.'
    else
        # Removed only when IT is what nginx rejects: a fresh install fails
        # the test for want of a TLS certificate, and dropping the snippet
        # then left it out until the next upgrade.
        mv -f '@MTLS_SNIPPET@' '@MTLS_SNIPPET@.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '@MTLS_SNIPPET@.try'
            echo '[!] Agent certificate settings left out of nginx for now.'
        else
            mv -f '@MTLS_SNIPPET@.try' '@MTLS_SNIPPET@'
        fi
    fi
fi
if [ "$sm_have_nginx" = 1 ]; then
    # Post-quantum (28.18): tell each agent which key exchange its connection
    # negotiated, so the server can list the hosts still on classical key
    # exchange.  Rewritten on every upgrade through the agent-mtls include
    # every installed configuration already has -- no hand edit, ever.  Kept
    # only if nginx accepts it (nginx before 1.21.5 has no $ssl_curve, and a
    # fresh install has no certificate yet); a rejected rewrite puts the
    # previous copy back, and the next upgrade tries again.
    mkdir -p "$(dirname '@TLS_GROUP_SNIPPET@')"
    if [ -f '@TLS_GROUP_SNIPPET@' ]; then cp -p '@TLS_GROUP_SNIPPET@' '@TLS_GROUP_SNIPPET@.prev'; fi
    printf '%s\\n' @PQ_SNIPPET_LINES@ > '@TLS_GROUP_SNIPPET@'
    if $sm_nginx -t >/dev/null 2>&1; then
        rm -f '@TLS_GROUP_SNIPPET@.prev'
        # A graceful reload, here: the one below runs only when the
        # certificate sits at the packaged path, and many sites keep theirs
        # elsewhere (certbot's live directory, for one).
        $sm_reload >/dev/null 2>&1 || true
    else
        # Is it THIS file nginx rejects?  Test without it.  A fresh install
        # fails for want of a TLS certificate, and dropping the snippet then
        # left a new server with no key-exchange report and no enforcement
        # until its next upgrade (found on FreeBSD 15, 2026-12-10).
        mv -f '@TLS_GROUP_SNIPPET@' '@TLS_GROUP_SNIPPET@.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '@TLS_GROUP_SNIPPET@.try'
            if [ -f '@TLS_GROUP_SNIPPET@.prev' ]; then
                mv -f '@TLS_GROUP_SNIPPET@.prev' '@TLS_GROUP_SNIPPET@'
            else
                echo '[!] Key-exchange report for agents left out of nginx for now.'
            fi
        else
            # Something else (the certificate) fails: keep the new snippet.
            mv -f '@TLS_GROUP_SNIPPET@.try' '@TLS_GROUP_SNIPPET@'
            rm -f '@TLS_GROUP_SNIPPET@.prev'
        fi
    fi
fi
if [ "$sm_have_nginx" = 1 ]; then
    # Post-quantum (28.18): can this nginx offer X25519MLKEM768 at all?
    pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*running with ((OpenSSL|LibreSSL) [0-9.]+).*/\\1/p' | head -n 1)
    [ -n "$pq_tls" ] || pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*built with ((OpenSSL|LibreSSL) [0-9.]+).*/\\1/p' | head -n 1)
    case "$pq_tls" in
        "OpenSSL 3."[5-9]*|"OpenSSL 3."[1-9][0-9]*|"OpenSSL "[4-9]*|"LibreSSL 4."[3-9]*|"LibreSSL "[5-9]*)
            echo "[OK] nginx can offer post-quantum key exchange ($pq_tls)." ;;
        "")
            echo "[!] Could not tell which TLS library nginx uses ($sm_nginx -V)." ;;
        *)
            echo "[!] nginx uses $pq_tls: it CANNOT offer post-quantum key exchange."
            echo '    Every connection stays classical until the operating system or nginx'
            echo '    is upgraded to OpenSSL 3.5+ (or LibreSSL 4.3+).  See the POST-QUANTUM install notes.'
            if [ '@SM_OFFERED@' = yes ]; then
                echo '    Or install the sysmanage-nginx package from this release (nginx with'
                echo '    OpenSSL 3.5): it takes ports 80 and 443 when this nginx serves only SysManage.'
            fi ;;
    esac
fi
if [ ! -f "$sm_crt" ] || [ ! -f "$sm_key" ]; then
    echo ''
    echo '[!] TLS certificate NOT FOUND - nginx will refuse to start.'
    echo "    expected: $sm_crt"
    echo "              $sm_key"
    echo '    (named in @CERT_FILE@)'
    echo '    Install them (see the TLS section above), then run:'
    echo "        $sm_nginx -t && $sm_reload"
    echo '    nginx was left alone, so anything already serving keeps serving.'
elif [ "$sm_have_nginx" != 1 ]; then
    echo '[!] nginx is not installed; SysManage serves the console through it.'
elif $sm_nginx -t >/dev/null 2>&1; then
    $sm_reload >/dev/null 2>&1 || true
    echo '[OK] nginx configuration is valid; reloaded.'
else
    echo '[!] nginx REJECTED the configuration:'
    $sm_nginx -t 2>&1 | sed 's/^/      /'
fi
if [ -x '@SM_TAKEOVER@' ] && [ -f "$sm_crt" ]; then
    # sysmanage-nginx installed before this server, or before its
    # certificate: it takes ports 80 and 443 now (once only; a no-op after).
    @SM_TAKEOVER_ENV@'@SM_TAKEOVER@' start || true
fi"""

# What the package writes into agent-mtls-tls-group.conf (28.18), inside the
# TLS server block of every installed configuration.  Server-level ``if`` runs
# before any location, so this reaches every request with no other edit.
#   - Each response names the key exchange its connection negotiated, and
#     whether this server requires post-quantum: a current agent checks both
#     with a token-free request before it sends anything else.
#   - The requirement is the flag file the server writes when an admin turns
#     on "Refuse classical connections" -- checked per request, so turning it
#     on or off needs no reload.  With it on, an agent path over a classical
#     connection is refused with 426 by the server, which records the attempt.
#   - Turning the requirement ON is refused from a classical browser, so an
#     admin cannot lock themselves out (turning it off is always allowed).
# nginx prints a hybrid group by name where its OpenSSL can, else by codepoint.
PQ_SNIPPET = (
    "# Written by the SysManage package (rewritten on upgrade): post-quantum.",
    "add_header X-SysManage-TLS-Group $ssl_curve always;",
    'set $sysmanage_pq_required "";',
    'if (-f "@PQ_FLAG@") { set $sysmanage_pq_required "r"; }',
    "add_header X-SysManage-PQ-Required $sysmanage_pq_required always;",
    'set $sysmanage_pq_classical "c";',
    'if ($ssl_curve ~* "mlkem|^0x11e[bcd]$") { set $sysmanage_pq_classical ""; }',
    'set $sysmanage_pq_agent "";',
    'if ($uri ~ "^/(api/agent/|api/(v1/)?host/register|ws(/|$))") { set $sysmanage_pq_agent "a"; }',
    # Passed on a classical connection even when it is refused: the browser
    # page itself, and the air-gap package trees (signed public packages, no
    # credentials; apt and dnf often cannot do post-quantum yet).
    'set $sysmanage_pq_pass "";',
    'if ($uri ~ "^/(pq-browser|airgap-repo|airgap-tools)/") { set $sysmanage_pq_pass "p"; }',
    'set $sysmanage_pq_gate "$sysmanage_pq_required$sysmanage_pq_classical$sysmanage_pq_agent$sysmanage_pq_pass";',
    # Refused agents go to the server, which records who tried and answers 426
    # (backend/api/agent_pq_refused.py), so the admin sees them; the trailing
    # "?" drops the original query string (a token in a WebSocket URL).
    'if ($sysmanage_pq_gate = "rca") { rewrite ^ /api/agent/pq-refused?path=$uri? last; }',
    # A browser gets the page in its first language (frontend/public/pq-browser,
    # scripts/render_pq_browser_pages.py); a redirect, so no cache stores the
    # page under the app's own addresses.
    'set $sysmanage_pq_lang "en";',
    'if ($http_accept_language ~ "^(ar|de|es|fr|hi|it|ja|ko|nl|pt|ru)") { set $sysmanage_pq_lang $1; }',
    'if ($http_accept_language ~* "^zh") { set $sysmanage_pq_lang "zh_CN"; }',
    'if ($http_accept_language ~* "^zh-(tw|hk|mo|hant)") { set $sysmanage_pq_lang "zh_TW"; }',
    'if ($sysmanage_pq_gate = "rc") { return 302 /pq-browser/$sysmanage_pq_lang.html; }',
    'set $sysmanage_pq_require "";',
    'if ($uri ~ "^/api/(v1/)?security/post-quantum/require") { set $sysmanage_pq_require "q"; }',
    'set $sysmanage_pq_gate "$sysmanage_pq_require$sysmanage_pq_classical";',
    'if ($sysmanage_pq_gate = "qc") { return 426 "Your browser connected with classical key exchange: use a current browser to require post-quantum.\\n"; }',
)


def pq_flag(platform: str) -> str:
    """The flag file the server writes (backend/services/post_quantum.py)."""
    root = PLATFORMS[platform]["AIRGAP_ROOT"].strip('"').rstrip("/")
    return root.rsplit("/", 1)[0] + "/tls/post-quantum-required"


def _pq_snippet_lines(platform: str) -> str:
    flag = pq_flag(platform)
    for line in PQ_SNIPPET:
        if "'" in line:
            raise SystemExit(f"ERROR: a quote in the post-quantum snippet: {line!r}")
    return " \\\n        ".join(
        "'" + line.replace("@PQ_FLAG@", flag) + "'" for line in PQ_SNIPPET
    )


PREFLIGHT_BEGIN = (
    "# BEGIN GENERATED TLS PREFLIGHT - edit scripts/render_nginx_configs.py"
)
PREFLIGHT_END = "# END GENERATED TLS PREFLIGHT"


def preflight_block(platform: str, indent: str = "") -> str:
    """Shell that checks for the certificate BEFORE touching nginx.

    Without this, a fresh install runs ``nginx -t``, watches it fail because no
    certificate exists yet, and prints "nginx configuration may need manual
    review" -- which describes neither what is wrong nor what to do.  The
    configuration is fine; the certificate is missing, and that is a different
    problem with a different fix.

    It also declines to reload when the certificate is absent.  Reloading would
    take down a site that is currently serving perfectly well on the old
    configuration, in order to apply one nginx has already refused.
    """
    text = SELECTOR + nginx_site_tls.PREFLIGHT_SNIPPETS
    text += nginx_proxy_auth.SECRET_SHELL + nginx_proxy_auth.SITE_PATCH_SHELL
    text += nginx_proxy_auth.SITE_CHECK_SHELL
    text += PREFLIGHT
    values = _tls_values(platform)
    # A platform with no sysmanage-nginx tests a path that never exists.
    sm_bin, sm_conf, sm_reload = SM_NGINX.get(
        platform, ("/nonexistent/sysmanage-nginx", "/nonexistent", "true")
    )
    values.update(
        SM_BIN=sm_bin,
        SM_CONF=sm_conf,
        SM_RELOAD=sm_reload,
        SM_TAKEOVER=sm_bin.replace("/sbin/nginx", "/libexec/takeover.sh"),
        SM_OFFERED="yes" if platform in SM_NGINX else "no",
        # FreeBSD's pkg kills every process a package script leaves running,
        # so from one, takeover.sh only switches rc.conf and says what to run.
        SM_TAKEOVER_ENV="SYSMANAGE_NGINX_FROM_PKG=1 " if platform == "freebsd" else "",
    )
    # Beside the mTLS snippet, and matched by the same include glob.
    values["TLS_GROUP_SNIPPET"] = values["MTLS_SNIPPET"].replace(
        "agent-mtls.conf", "agent-mtls-tls-group.conf"
    )
    values["PQ_SNIPPET_LINES"] = _pq_snippet_lines(platform)
    values["PROXY_AUTH_SNIPPET"] = nginx_proxy_auth.snippet_path(values)
    values["PROXY_AUTH_GROUP"] = nginx_proxy_auth.DEFAULT_GROUP
    for key, value in values.items():
        text = text.replace(f"@{key}@", value)
    # The FreeBSD table serves the port too (%%PREFIX%%, filled in by the
    # ports tree); the binary package installs under /usr/local.
    text = text.replace("%%PREFIX%%", "/usr/local")
    lines = [f"{indent}{PREFLIGHT_BEGIN}"]
    lines += [f"{indent}{line}" if line else "" for line in text.split("\n")]
    lines.append(f"{indent}{PREFLIGHT_END}")
    return "\n".join(lines) + "\n"


def _escape_for(script, block: str) -> str:
    """rpm expands macros in a spec's scriptlets: a bare ``%S`` (from
    ``date +%Y%m%d%H%M%S``) is its SOURCE macro and fails the build ("%S:
    argument expected", rpm 6, 2026-12-23).  ``%%`` is rpm's literal percent,
    so the scriptlet runs exactly the generated shell."""
    if Path(script).suffix == ".spec":
        return block.replace("%", "%%")
    return block


def inject_preflight(platform: str, check: bool) -> str:
    """Refresh the generated preflight inside the post-install scripts."""
    problems = [
        _replace_block(
            script,
            PREFLIGHT_BEGIN,
            PREFLIGHT_END,
            lambda indent, script=script: _escape_for(
                script, preflight_block(platform, indent)
            ),
            check,
            "TLS preflight",
        )
        for script in _post_install_scripts(platform)
    ]
    return "; ".join(p for p in problems if p)


# Windows and OpenBSD have no package post-install script that writes the
# post-quantum snippet, so it is generated into the script that does run as
# administrator there: install-nginx.ps1 (every install and upgrade) and the
# OpenBSD rc script's rc_pre (every start, so after every upgrade).
PQ_BEGIN = (
    "# BEGIN GENERATED POST-QUANTUM SNIPPET - edit scripts/render_nginx_configs.py"
)
PQ_END = "# END GENERATED POST-QUANTUM SNIPPET"
PQ_SCRIPTS = {
    "windows": REPO / "installer" / "windows" / "install-nginx.ps1",
    "openbsd": REPO / "installer" / "openbsd" / "files" / "sysmanage.rc",
}


def pq_block(platform: str, indent: str) -> str:
    """The snippet's lines as a PowerShell array or a shell function."""
    flag = pq_flag(platform)
    lines = [line.replace("@PQ_FLAG@", flag) for line in PQ_SNIPPET]
    for line in lines:
        if "'" in line:
            raise SystemExit(f"ERROR: a quote in the post-quantum snippet: {line!r}")
    if platform == "windows":
        body = ["$PqSnippetLines = @("] + [f"    '{line}'" for line in lines] + [")"]
    else:
        body = ["sysmanage_pq_snippet() {", "\tprintf '%s\\n' \\"]
        body += [f"\t    '{line}' \\" for line in lines[:-1]]
        body += [f"\t    '{lines[-1]}'", "}"]
    out = [f"{indent}{PQ_BEGIN}"] + [f"{indent}{line}" for line in body]
    return "\n".join(out + [f"{indent}{PQ_END}"]) + "\n"


def inject_pq(platform: str, check: bool) -> str:
    """Refresh the generated post-quantum snippet in a Windows/OpenBSD script."""
    script = PQ_SCRIPTS.get(platform)
    if script is None or not script.is_file():
        return ""
    if PQ_BEGIN not in script.read_text(encoding="utf-8"):
        return f"{script.relative_to(REPO)}: post-quantum snippet markers missing"
    return _replace_block(
        script,
        PQ_BEGIN,
        PQ_END,
        lambda indent: pq_block(platform, indent),
        check,
        "post-quantum snippet",
    )


def inject_message(platform: str, check: bool) -> str:
    """Refresh the generated block inside the post-install scripts.

    Returns a problem description, or "" when the files are already correct or
    have no markers (a platform that has not opted in yet).
    """
    problems = [
        _replace_block(
            script,
            BEGIN_MARKER,
            END_MARKER,
            lambda indent: shell_block(platform, indent),
            check,
            "TLS message",
        )
        for script in _post_install_scripts(platform)
    ]
    return "; ".join(p for p in problems if p)


def message_target_for(platform: str) -> Path:
    return REPO / "installer" / platform / "tls-setup-message.txt"


def target_for(platform: str) -> Path:
    return REPO / "installer" / platform / "sysmanage-nginx.conf"


# The FreeBSD port copy carries this provenance note above the shared body.
# Spelled out rather than sniffed from the existing file: the first attempt
# detected "leading comment lines", which swallowed the template's own opening
# comments too because nothing blank separated them -- and the result was not
# idempotent, so --check failed immediately after a write.
PORT_HEADER = """# Installed by sysutils/sysmanage as %%PREFIX%%/etc/nginx/
# sysmanage-nginx.conf.sample.
#
# This file lives in the PORT, not in the release tarball.  The tarball's
# installer/freebsd/sysmanage-nginx.conf is whatever shipped with the tag,
# so a port that installed it could not fix its own nginx configuration
# without cutting a new release -- on 2026-08-11 the port duly installed a
# tagged copy that still served plain HTTP on port 3000 from a Linux path,
# while the corrected TLS version sat unused in the source tree.

"""


# The Windows nginx version+hash is pinned in TWO files: the installer that
# verifies the archive, and the air-gap bundler that stages it.  They must
# agree -- a bundled archive whose hash the installer does not expect is
# refused on a disconnected network, where nobody can go and check upstream.
# Same duplicated-constant hazard the config drift check exists for, so it is
# checked in the same place.
WIN_INSTALLER = REPO / "installer" / "windows" / "install-nginx.ps1"
WIN_BUNDLER = REPO / "scripts" / "buildAirGapBundle.sh"


def check_windows_nginx_pin() -> list:
    """Problems with the Windows nginx version/hash pin, or []."""
    problems = []
    if not (WIN_INSTALLER.is_file() and WIN_BUNDLER.is_file()):
        return ["windows nginx pin: installer or bundler missing"]
    inst = WIN_INSTALLER.read_text(encoding="utf-8")
    bund = WIN_BUNDLER.read_text(encoding="utf-8")

    def grab(text, pattern):
        found = re.search(pattern, text)
        return found.group(1) if found else None

    # (what, installer pattern, bundler pattern): every pin must match.
    # nginx.org publishes only PGP signatures; both digests are our own, of
    # the archive whose signature was checked (ROADMAP 28.28, SHA-512).
    pins = (
        (
            "VERSION",
            r'\$NginxVersion\s*=\s*"([0-9.]+)"',
            r'NGINX_WIN_VERSION="([0-9.]+)"',
        ),
        (
            "SHA256",
            r'\$NginxSha256\s*=\s*"([a-f0-9]{64})"',
            r'NGINX_WIN_SHA256="([a-f0-9]{64})"',
        ),
        (
            "SHA512",
            r'\$NginxSha512\s*=\s*"([a-f0-9]{128})"',
            r'NGINX_WIN_SHA512="([a-f0-9]{128})"',
        ),
    )
    for what, inst_re, bund_re in pins:
        iv, bv = grab(inst, inst_re), grab(bund, bund_re)
        if iv is None or bv is None:
            side = "installer" if iv is None else "bundler"
            problems.append(f"windows nginx pin: could not find {side} {what.lower()}")
        elif iv != bv:
            problems.append(
                f"windows nginx {what} differs: installer {iv[:16]} vs bundler {bv[:16]}"
            )
    return problems


def _sync_config(platform, check, problems, written):
    """Check (or write) one platform's rendered nginx config."""
    target = target_for(platform)
    rendered = render(platform)
    if not check:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered, encoding="utf-8")
        written.append(str(target.relative_to(REPO)))
        return
    if not target.is_file():
        problems.append(f"{target.relative_to(REPO)}: missing")
        return
    current = target.read_text(encoding="utf-8")
    if current != rendered:
        diff = "\n".join(
            difflib.unified_diff(
                current.splitlines(),
                rendered.splitlines(),
                fromfile=f"{target.relative_to(REPO)} (on disk)",
                tofile="rendered from template",
                lineterm="",
                n=1,
            )
        )
        problems.append(f"{target.relative_to(REPO)} has drifted:\n{diff}")


def _sync_message(platform, check, problems, written):
    """Check (or write) one platform's TLS message file."""
    message_target = message_target_for(platform)
    message = tls_message(platform)
    if not check:
        message_target.write_text(message, encoding="utf-8")
        written.append(str(message_target.relative_to(REPO)))
    elif not message_target.is_file():
        problems.append(f"{message_target.relative_to(REPO)}: missing")
    elif message_target.read_text(encoding="utf-8") != message:
        problems.append(
            f"{message_target.relative_to(REPO)} has drifted from the template"
        )


def _sync_platform(platform, check, problems, written):
    """Config, TLS message and injected blocks of one platform."""
    _sync_config(platform, check, problems, written)
    _sync_message(platform, check, problems, written)
    for injector in (inject_message, inject_preflight, inject_pq):
        problem = injector(platform, check)
        if problem:
            problems.append(problem)


def _sync_port_copy(check, problems, written):
    """Check (or write) the FreeBSD port copy: same body, its own header."""
    body = render("freebsd", includes=False)
    expected = PORT_HEADER + body
    if not check:
        PORT_COPY.write_text(expected, encoding="utf-8")
        written.append(str(PORT_COPY.relative_to(REPO)))
    elif PORT_COPY.read_text(encoding="utf-8") != expected:
        problems.append(f"{PORT_COPY.relative_to(REPO)} has drifted from the template")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="do not write; exit non-zero if any rendered file differs",
    )
    args = parser.parse_args()

    if not TEMPLATE.is_file():
        sys.exit(f"ERROR: template not found at {TEMPLATE}")

    problems = []
    written = []

    # Checked in both modes: a drifted pin is wrong whether or not anything
    # else needs rewriting, and this script cannot repair it (the correct hash
    # depends on which nginx you intend to ship).
    problems.extend(check_windows_nginx_pin())

    for platform in sorted(PLATFORMS):
        _sync_platform(platform, args.check, problems, written)
    problems.extend(nginx_proxy_auth.sync_functions(_replace_block, args.check))

    # The FreeBSD port copy: same body, its own header.
    if PORT_COPY.is_file():
        _sync_port_copy(args.check, problems, written)

    if args.check:
        if problems:
            print("nginx configs are out of sync with the template:\n")
            for problem in problems:
                print(f"  {problem}\n")
            print("Run: python3 scripts/render_nginx_configs.py")
            return 1
        print(f"[OK] all {len(PLATFORMS)} nginx configs match the template")
        return 0

    for path in written:
        print(f"  wrote {path}")
    print(f"[OK] rendered {len(written)} nginx configs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
