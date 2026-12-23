# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""nginx's proxy secret, for the installers (render_nginx_configs.py).

The backend believes X-SSL-Client-Cert (agent mutual TLS) and the address
headers only from a request carrying a per-install secret that nginx sends
(backend/security/proxy_auth.py).  Any local process can reach the backend's
loopback port; only root and the service can read the secret.

The secret lives in ``agent-mtls-proxy-auth.conf`` beside the other agent
snippets, so the ``agent-mtls*.conf`` include every packaged site already has
picks it up -- an upgraded server needs no new include line.  It is made ONCE
(on the first install or upgrade that has this code) and kept: rewriting it
on every upgrade would refuse requests in flight between the backend reading
the new one and nginx reloading.

The same shell is generated into:
  * the packages' post-install preflight (deb, rpm, Arch, Alpine, FreeBSD
    and NetBSD packages, macOS), before nginx is tested and reloaded and
    before an upgraded server is started again;
  * the rc scripts that run as root before the server starts where no
    package script runs (OpenBSD's package and port, the FreeBSD port) and
    the snap's wrapper, as a function between markers.  In the rc scripts
    the function also patches the admin's copy of the example site file
    (RC_SITE_FILES), as the packages' preflight patches theirs.
Windows writes it from install-nginx.ps1; the container image from the nginx
container's entrypoint.
"""

from pathlib import Path
from typing import Dict

REPO = Path(__file__).resolve().parent.parent

SNIPPET_NAME = "agent-mtls-proxy-auth.conf"

# The shell that makes the file.  POSIX sh (also bash under set -e): every
# command that may fail is tested.  od reads /dev/urandom on every platform
# (no openssl needed).  The group is the service's where it has one (the
# server runs as sysmanage there); where the server runs as root (macOS,
# OpenBSD, Alpine, the snap) the file is root's alone.
SECRET_SHELL = """# nginx's proxy secret (2026-12-22): nginx sends it on every request it
# proxies, and the server believes X-SSL-Client-Cert (agent certificates)
# and X-Forwarded-For only from a request carrying it -- any local process
# can reach the server's loopback port, only root and the service can read
# this file.  Made once, then kept.
sm_pa='@PROXY_AUTH_SNIPPET@'
if ! grep -Eq '^set [$]sysmanage_proxy_auth "[0-9a-f]{64}";$' "$sm_pa" 2>/dev/null; then
    mkdir -p "$(dirname "$sm_pa")" || true
    sm_pa_hex=$(od -An -N32 -tx1 /dev/urandom 2>/dev/null | tr -d ' \\n')
    if [ "${#sm_pa_hex}" -eq 64 ] && (umask 077 && printf '%s\\n' \\
        '# Written by the SysManage package: the nginx proxy secret.  Keep it private.' \\
        "set \\$sysmanage_proxy_auth \\"$sm_pa_hex\\";" > "$sm_pa.new") && mv -f "$sm_pa.new" "$sm_pa"; then
        echo '[OK] nginx proxy secret created.'
    else
        rm -f "$sm_pa.new" || true
        echo '[!] Could not create the nginx proxy secret: agent certificates are ignored until it exists.'
    fi
fi
if [ -f "$sm_pa" ]; then
    # /etc/group first: a lookup of a group that does not exist can wait on a
    # network directory (seen on a workstation: getent hung on systemd-userdbd).
    if grep -q '^@PROXY_AUTH_GROUP@:' /etc/group 2>/dev/null && chgrp @PROXY_AUTH_GROUP@ "$sm_pa" 2>/dev/null; then
        chmod 0640 "$sm_pa" || true
    else
        chmod 0600 "$sm_pa" || true
    fi
fi
"""

# The packages' preflight only: a site file kept from before (an admin's
# edited copy, which the package manager does not replace) may not send the
# secret.  The upgrade adds what is missing, and nothing else:
#   * ``set $sysmanage_proxy_auth "";`` before the agent-mtls*.conf include
#     (the include's own ``set`` then wins), unless the file sets it already;
#   * ``proxy_set_header X-SysManage-Proxy-Auth ...`` in each block that sends
#     X-SSL-Client-Cert and does not send it yet (put before the block's
#     closing brace, so it is only ever sent where the certificate goes).
# Idempotent: the second run produces the same file and is a no-op (cksum).
# Only the packaged site file is touched -- never the admin's backups beside
# it -- and only when it has the agent-mtls*.conf include (without it the
# secret is never loaded).  A backup goes beside the secret, outside every
# directory nginx loads (Homebrew loads all of servers/*).  If nginx accepted
# the configuration before and refuses it after, the backup is put back.
SITE_PATCH_AWK = r"""function n(s, c,   k, i) { k = 0; for (i = 1; i <= length(s); i++) if (substr(s, i, 1) == c) k++; return k }
function lead(s,   t) { t = s; sub(/[^ \t].*$/, "", t); return t }
{
    code = $0; sub(/#.*$/, "", code)
    if (needset && code ~ /^[ \t]*include[ \t][^;]*agent-mtls[*][.]conf[ \t]*;/) {
        print lead($0) "set $sysmanage_proxy_auth \"\";"; needset = 0
    }
    if (code ~ /X-SysManage-Proxy-Auth/) pend = 0
    closes = n(code, "}")
    if (pend && closes > 0 && depth - closes < pdepth) {
        print pind "proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;"; pend = 0
    }
    print
    depth += n(code, "{") - closes
    if (code ~ /^[ \t]*proxy_set_header[ \t]+X-SSL-Client-Cert[ \t]/) { pend = 1; pdepth = depth; pind = lead($0) }
}
"""

SITE_PATCH_SHELL = """# The packaged site file sends the proxy secret (2026-12-23): add only what
# is missing; a second run changes nothing.
sm_site='@CONF_PATH@'
if [ -f "$sm_site" ] && [ ! -L "$sm_site" ] && grep -q 'X-SSL-Client-Cert' "$sm_site" 2>/dev/null \\
    && grep -Eq '^[[:space:]]*include[[:space:]][^;#]*agent-mtls[*][.]conf' "$sm_site" 2>/dev/null; then
    sm_bk_dir="$(dirname "$sm_pa")/site-backups"
    sm_needset=1
    if grep -Eq '^[[:space:]]*set[[:space:]]+[$]sysmanage_proxy_auth[[:space:]]' "$sm_site" 2>/dev/null; then sm_needset=0; fi
    if mkdir -p "$sm_bk_dir" 2>/dev/null && awk -v needset="$sm_needset" '@SITE_PATCH_AWK@' "$sm_site" > "$sm_bk_dir/.new" 2>/dev/null; then
        # cksum, not cmp: cmp is diffutils, absent from minimal EL systems,
        # where every upgrade then rewrote the file (Rocky 9, 2026-12-23).
        if [ "$(cksum < "$sm_bk_dir/.new")" = "$(cksum < "$sm_site")" ]; then
            rm -f "$sm_bk_dir/.new" || true
        else
            sm_t_before=1
            if [ "$sm_have_nginx" = 1 ] && ! $sm_nginx -t >/dev/null 2>&1; then sm_t_before=0; fi
            sm_bk="$sm_bk_dir/$(basename "$sm_site").bak-$(date +%Y%m%d%H%M%S)-proxy-auth"
            # cat > keeps the file's owner, mode and inode (and any symlink to it).
            if cp -p "$sm_site" "$sm_bk" && cat "$sm_bk_dir/.new" > "$sm_site"; then
                if [ "$sm_have_nginx" = 1 ] && [ "$sm_t_before" = 1 ] && ! $sm_nginx -t >/dev/null 2>&1; then
                    cat "$sm_bk" > "$sm_site" || true
                    echo "[!] $sm_site: nginx refused the proxy secret lines, so the file was put back as it was."
                    echo "    Add them by hand (see the packaged site file), then reload nginx."
                else
                    echo "[OK] $sm_site now sends the proxy secret (your old copy: $sm_bk)."
                fi
            else
                echo "[!] Could not update $sm_site (your old copy, if made: $sm_bk)."
            fi
            rm -f "$sm_bk_dir/.new" || true
        fi
    else
        rm -f "$sm_bk_dir/.new" 2>/dev/null || true
    fi
fi
""".replace(
    "@SITE_PATCH_AWK@", SITE_PATCH_AWK.replace("'", "'\\''")
)

# Whatever the patch could not fix: say so at the upgrade.
SITE_CHECK_SHELL = """if [ -f '@CONF_PATH@' ] && ! grep -q 'X-SysManage-Proxy-Auth' '@CONF_PATH@' 2>/dev/null; then
    echo '[!] @CONF_PATH@ does not send the proxy secret, so the server now'
    echo '    IGNORES agent certificates: with agent certificates Enforced, hosts that'
    echo '    have one are refused.  Add to each proxied location (/api/ and /ws):'
    echo '        proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;'
    echo '    (or take the packaged site file), then reload nginx.'
fi
"""

DEFAULT_GROUP = "sysmanage"

FUNCTION_BEGIN = "# BEGIN GENERATED PROXY SECRET - edit scripts/nginx_proxy_auth.py"
FUNCTION_END = "# END GENERATED PROXY SECRET"

# Scripts that define ``sysmanage_proxy_secret`` (and call it themselves
# before the server starts): path -> (where the file goes, its group).
FUNCTION_SCRIPTS: Dict[Path, tuple] = {
    REPO
    / "installer"
    / "openbsd"
    / "files"
    / "sysmanage.rc": (
        "/etc/sysmanage/nginx/" + SNIPPET_NAME,
        DEFAULT_GROUP,
    ),
    # The port's server runs as _sysmanage (daemon_user).
    REPO
    / "packaging"
    / "openbsd-ports"
    / "sysutils"
    / "sysmanage"
    / "pkg"
    / "sysmanage.rc": (
        "/etc/sysmanage/nginx/" + SNIPPET_NAME,
        "_sysmanage",
    ),
    # The ports tree fills in %%PREFIX%% (SUB_FILES / USE_RC_SUBR).
    REPO
    / "packaging"
    / "freebsd-ports"
    / "sysutils"
    / "sysmanage"
    / "files"
    / "sysmanage.in": (
        "%%PREFIX%%/etc/sysmanage/nginx/" + SNIPPET_NAME,
        DEFAULT_GROUP,
    ),
    # The snap's wrapper: $SNAP_DATA is known only at run time.
    REPO
    / "installer"
    / "snap"
    / "snapcraft.yaml": (
        "$SNAP_DATA/nginx/" + SNIPPET_NAME,
        "root",
    ),
}


# The rc scripts above whose OS has the admin copy the example site file by
# hand (the port's MESSAGE / pkg-message): no package script ever sees it,
# so the rc script patches it (SITE_PATCH_SHELL, same idempotent edit) on
# every start, as root, before the server starts.  An rc script must not
# restart nginx: when it changed the file it prints the one command that
# reloads it.  script -> (site file, system nginx, its reload command,
# sysmanage-nginx binary, its nginx.conf, its reload command).
_OPENBSD_SITE = (
    "/etc/nginx/conf.d/sysmanage-nginx.conf",
    "/usr/local/sbin/nginx",
    "rcctl reload nginx",
    "/usr/local/lib/sysmanage-nginx/sbin/nginx",
    "/etc/sysmanage-nginx/nginx.conf",
    "rcctl reload sysmanage_nginx",
)
RC_SITE_FILES: Dict[Path, tuple] = {
    REPO / "installer" / "openbsd" / "files" / "sysmanage.rc": _OPENBSD_SITE,
    REPO
    / "packaging"
    / "openbsd-ports"
    / "sysutils"
    / "sysmanage"
    / "pkg"
    / "sysmanage.rc": _OPENBSD_SITE,
    REPO
    / "packaging"
    / "freebsd-ports"
    / "sysutils"
    / "sysmanage"
    / "files"
    / "sysmanage.in": (
        "%%PREFIX%%/etc/nginx/sysmanage-nginx.conf",
        "%%PREFIX%%/sbin/nginx",
        "service nginx reload",
        "%%PREFIX%%/lib/sysmanage-nginx/sbin/nginx",
        "%%PREFIX%%/etc/sysmanage-nginx/nginx.conf",
        "service sysmanage_nginx reload",
    ),
}

# Around SITE_PATCH_SHELL in an rc script.  Which nginx serves the site is
# chosen as the packages' preflight chooses it.  A change nginx refused (the
# file put back) is remembered by the file's checksum in site-backups/.refused,
# so later starts neither retry it nor leave another backup each time; any
# edit to the file clears that.
RC_SITE_BEFORE = """# The admin's copy of the example site file (2026-12-23): the same
# idempotent patch the packages' preflight applies to theirs.
sm_nginx_bin='@SYS_NGINX@'
sm_nginx='@SYS_NGINX@'
sm_reload='@SYS_RELOAD@'
if [ -x '@SM_BIN@' ]; then
    sm_nginx_bin='@SM_BIN@'
    sm_nginx='@SM_BIN@ -c @SM_CONF@'
    sm_reload='@SM_RELOAD@'
fi
sm_have_nginx=0
if [ -x "$sm_nginx_bin" ]; then sm_have_nginx=1; fi
sm_site_was=$(cksum < '@CONF_PATH@' 2>/dev/null || true)
sm_refused="$(dirname "$sm_pa")/site-backups/.refused"
if [ -n "$sm_site_was" ] && [ "$(cat "$sm_refused" 2>/dev/null)" = "$sm_site_was" ]; then
    sm_site_was=''
fi
if [ -n "$sm_site_was" ]; then
sm_nbk=$(find "$(dirname "$sm_pa")/site-backups" -name '*-proxy-auth' 2>/dev/null | wc -l)
"""

RC_SITE_AFTER = """sm_site_now=$(cksum < '@CONF_PATH@' 2>/dev/null || true)
if [ "$sm_site_now" != "$sm_site_was" ]; then
    echo "    Reload nginx to use it: $sm_reload"
elif [ "$(find "$(dirname "$sm_pa")/site-backups" -name '*-proxy-auth' 2>/dev/null | wc -l)" -gt "$sm_nbk" ]; then
    printf '%s\\n' "$sm_site_was" > "$sm_refused" 2>/dev/null || true
fi
fi
"""


def rc_site_shell(site: tuple) -> str:
    """The rc script's site patch for one RC_SITE_FILES row."""
    conf, sys_nginx, sys_reload, sm_bin, sm_conf, sm_reload = site
    text = RC_SITE_BEFORE + SITE_PATCH_SHELL + RC_SITE_AFTER
    for key, value in (
        ("@CONF_PATH@", conf),
        ("@SYS_NGINX@", sys_nginx),
        ("@SYS_RELOAD@", sys_reload),
        ("@SM_BIN@", sm_bin),
        ("@SM_CONF@", sm_conf),
        ("@SM_RELOAD@", sm_reload),
    ):
        text = text.replace(key, value)
    return text


def snippet_path(values: Dict[str, str]) -> str:
    """The secret file of a platform, from its row in PLATFORMS."""
    include = values["MTLS_INCLUDE"]
    return include.replace("agent-mtls*.conf", SNIPPET_NAME)


def secret_shell(path: str, group: str = DEFAULT_GROUP) -> str:
    """The shell that makes the secret file at ``path``."""
    text = SECRET_SHELL.replace("@PROXY_AUTH_SNIPPET@", path)
    return text.replace("@PROXY_AUTH_GROUP@", group)


def function_block(path: str, group: str, indent: str, site=None) -> str:
    """``sysmanage_proxy_secret() { ... }`` between the markers; with
    ``site`` (an RC_SITE_FILES row) it also patches that site file."""
    text = secret_shell(path, group)
    if site:
        text += rc_site_shell(site)
    body = text.rstrip("\n").split("\n")
    lines = [FUNCTION_BEGIN, "sysmanage_proxy_secret() {"]
    lines += [f"    {line}" if line else "" for line in body]
    lines += ["}", FUNCTION_END]
    return "\n".join(f"{indent}{line}" if line else "" for line in lines) + "\n"


def sync_functions(replace_block, check: bool) -> list:
    """Refresh (or check) the function in every FUNCTION_SCRIPTS file.
    ``replace_block`` is render_nginx_configs._replace_block."""
    problems = []
    for script, (path, group) in FUNCTION_SCRIPTS.items():
        if not script.is_file():
            continue
        if FUNCTION_BEGIN not in script.read_text(encoding="utf-8"):
            problems.append(f"{script.relative_to(REPO)}: proxy secret markers missing")
            continue
        problem = replace_block(
            script,
            FUNCTION_BEGIN,
            FUNCTION_END,
            lambda indent, path=path, group=group, script=script: function_block(
                path, group, indent, RC_SITE_FILES.get(script)
            ),
            check,
            "proxy secret function",
        )
        if problem:
            problems.append(problem)
    return problems
