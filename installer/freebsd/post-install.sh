#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# post-install for the FreeBSD server package; build_pkg_manifest.py puts
# it in +MANIFEST.

# Create sysmanage user and group if they don't exist
if ! pw groupshow sysmanage >/dev/null 2>&1; then
    pw groupadd sysmanage -g 9998
fi
if ! pw usershow sysmanage >/dev/null 2>&1; then
    pw useradd sysmanage -u 9998 -g sysmanage -h - -s /usr/sbin/nologin \
       -d /usr/local/lib/sysmanage -c "SysManage Server User"
fi

# Create directories
mkdir -p /usr/local/lib/sysmanage
mkdir -p /usr/local/etc/sysmanage
mkdir -p /var/lib/sysmanage
mkdir -p /var/log/sysmanage
mkdir -p /etc/sysmanage

# Ownership (2026-12-08): root owns everything root runs or reads as
# configuration; the service account owns only what it writes.  The install
# tree -- its private Python and .venv included -- was the service's
# (chown -R) while root ran code from it: the OpenBAO unseal helper on every
# start, this script's Python steps on every upgrade.  And root wrote the
# OpenBAO token into the service's /etc/sysmanage, through any link placed
# there.  Either let code running as sysmanage become root.  The server
# writes only /var/lib/sysmanage, /var/log/sysmanage and its agent CA in
# /etc/sysmanage/certs.  Re-run on every upgrade, so an existing install is
# put right too.
chown -R root:wheel /usr/local/lib/sysmanage
chmod -R go-w /usr/local/lib/sysmanage
chown -R sysmanage:sysmanage /var/lib/sysmanage
chown -R sysmanage:sysmanage /var/log/sysmanage
chown -R root:sysmanage /etc/sysmanage
chmod -R go-w /etc/sysmanage
chmod 750 /etc/sysmanage
install -d -o sysmanage -g sysmanage -m 0750 /etc/sysmanage/certs
chown -R sysmanage:sysmanage /etc/sysmanage/certs

# The server runs on the package's own Python (/usr/local/lib/sysmanage/
# python: CPython with OpenSSL 3.5 and every module requirements-prod.txt
# names, built by installer/bsd-python/build-runtime.sh; ROADMAP 28.18):
# FreeBSD's Pythons link base OpenSSL 3.0, which cannot negotiate
# post-quantum key exchange.  .venv only gives it a stable interpreter path
# that sees those modules; nothing is downloaded or compiled.  A .venv an
# earlier package made on FreeBSD's python3.12 is made again on this one,
# or an upgraded server would keep running the old interpreter.
# Where the release's own Python can (FreeBSD 15: base OpenSSL 3.5), the
# package carries none and depends on python312 and its py312-* modules.
cd /usr/local/lib/sysmanage || exit 1
RUNTIME_HOME=/usr/local/lib/sysmanage/python/bin
[ -x "$RUNTIME_HOME/python3.12" ] || RUNTIME_HOME=/usr/local/bin
if [ -d .venv ] && ! grep -qx "home = $RUNTIME_HOME" .venv/pyvenv.cfg 2>/dev/null; then
    rm -rf .venv
fi
if [ ! -x .venv/bin/python ]; then
    "$RUNTIME_HOME/python3.12" -m venv --system-site-packages --without-pip .venv
fi

# Use existing config or create symlink to system config
if [ -f /etc/sysmanage.yaml ]; then
    ln -sf /etc/sysmanage.yaml /usr/local/etc/sysmanage/config.yaml
elif [ ! -f /usr/local/etc/sysmanage/config.yaml ]; then
    cp /usr/local/etc/sysmanage/sysmanage.yaml.example \
       /usr/local/etc/sysmanage/config.yaml
    # Readable by the service account: sysmanage-migrate runs as it.
    chown root:sysmanage /usr/local/etc/sysmanage/config.yaml
    chmod 640 /usr/local/etc/sysmanage/config.yaml
    # Generate this install's secrets (Lucky 13 #12): jwt_secret, password_salt and
    # the recovery admin password -- only in a config just created from the example.
    ( cd /usr/local/lib/sysmanage && .venv/bin/python -m backend.config.install_secrets --apply /usr/local/etc/sysmanage/config.yaml ) || true
fi
# Size the database connection pool for THIS machine (Phase 22.2): adds a
# commented database_pool block only if the config has none -- an
# administrator's own values are never touched.
( cd /usr/local/lib/sysmanage && .venv/bin/python -m backend.persistence.pool_sizing --apply /usr/local/etc/sysmanage/config.yaml ) || true

# nginx: FreeBSD's stock nginx.conf includes no conf.d, so name our config
# once, first in the http block, where its servers become the default for
# ports 80 and 443 ahead of the stock "localhost" server.  The certificate
# goes in /usr/local/etc/sysmanage/tls (server.crt, server.key).
install -d -m 0755 /usr/local/etc/sysmanage/tls
# The server's data directory (backend/services/airgap_paths.py: FreeBSD's is
# /var/db/sysmanage).  The server writes tls/post-quantum-required there when
# an admin turns on "Refuse classical connections", and nginx checks it on
# every request; with no directory the switch failed with a 500 (found on
# FreeBSD 15, 2026-12-10).
install -d -o sysmanage -g sysmanage -m 0755 /var/db/sysmanage /var/db/sysmanage/tls
NGINX_CONF=/usr/local/etc/nginx/nginx.conf
if [ -f "$NGINX_CONF" ] && ! grep -q 'sysmanage-nginx.conf' "$NGINX_CONF"; then
    cp -p "$NGINX_CONF" "$NGINX_CONF.before-sysmanage"
    sed -i '' -e '/^[[:space:]]*http[[:space:]]*{/a\
    include /usr/local/etc/nginx/sysmanage-nginx.conf;
' "$NGINX_CONF"
fi

# Which nginx serves SysManage, agent mutual TLS, the post-quantum report and
# gate (28.18), whether this nginx can offer post-quantum key exchange at all
# (FreeBSD 14's links OpenSSL 3.0; FreeBSD 15's links 3.5), and handing ports
# 80 and 443 to sysmanage-nginx where it is installed.  Generated, as on every
# other platform: FreeBSD's was written by hand and never wrote the
# post-quantum include (found 2026-12-10).
# BEGIN GENERATED TLS PREFLIGHT - edit scripts/render_nginx_configs.py
# Which nginx serves SysManage (28.18): sysmanage-nginx where it is
# installed (this OS's own nginx cannot offer post-quantum key exchange),
# else the system's.
sm_nginx=nginx
sm_reload='service nginx reload'
if [ -x '/usr/local/lib/sysmanage-nginx/sbin/nginx' ]; then
    sm_nginx='/usr/local/lib/sysmanage-nginx/sbin/nginx -c /usr/local/etc/sysmanage-nginx/nginx.conf'
    sm_reload='service sysmanage_nginx reload'
fi
sm_have_nginx=0
if [ -x '/usr/local/lib/sysmanage-nginx/sbin/nginx' ] || command -v nginx >/dev/null 2>&1; then sm_have_nginx=1; fi
# Where nginx listens (2026-12-11): `http2 on;` only when every nginx that
# may read this site has it (1.25.1+) -- a system nginx still serves it until
# sysmanage-nginx takes the ports -- else the listen-line flag, which every
# nginx since 1.9.5 reads.  No nginx yet: the form every nginx reads.
sm_h2=listen
for sm_bin in nginx '/usr/local/lib/sysmanage-nginx/sbin/nginx'; do
    command -v "$sm_bin" >/dev/null 2>&1 || continue
    sm_v=$("$sm_bin" -v 2>&1 | sed -n -E 's|.*nginx/([0-9]+)[.]([0-9]+)[.]([0-9]+).*|\1 \2 \3|p')
    if [ -n "$sm_v" ] && echo "$sm_v" | awk '{ exit !($1 > 1 || ($1 == 1 && ($2 > 25 || ($2 == 25 && $3 >= 1)))) }'; then
        [ "$sm_h2" = old ] || sm_h2=on
    else
        sm_h2=old
    fi
done
mkdir -p "$(dirname '/usr/local/etc/sysmanage/nginx/tls-listen.conf')"
if [ "$sm_h2" = on ]; then
    printf '%s\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \
        'listen 443 ssl;' 'listen [::]:443 ssl;' 'http2 on;' > '/usr/local/etc/sysmanage/nginx/tls-listen.conf'
else
    printf '%s\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \
        'listen 443 ssl http2;' 'listen [::]:443 ssl http2;' > '/usr/local/etc/sysmanage/nginx/tls-listen.conf'
fi
# The certificate (2026-12-11): written ONCE, then the admin's.  An upgrade
# starts from the paths the site file names, so taking the packaged site file
# later keeps the site's own certificate.
sm_cert_re='s/^[[:space:]]*ssl_certificate[[:space:]]+([^;[:space:]]+);.*/\1/p'
sm_key_re='s/^[[:space:]]*ssl_certificate_key[[:space:]]+([^;[:space:]]+);.*/\1/p'
if [ ! -f '/usr/local/etc/sysmanage/nginx/tls-certificate.conf' ]; then
    sm_crt=$(sed -n -E "$sm_cert_re" '/usr/local/etc/nginx/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
    sm_key=$(sed -n -E "$sm_key_re" '/usr/local/etc/nginx/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
    if [ -z "$sm_crt" ] || [ -z "$sm_key" ]; then
        sm_crt='/usr/local/etc/sysmanage/tls/server.crt'
        sm_key='/usr/local/etc/sysmanage/tls/server.key'
    fi
    mkdir -p "$(dirname '/usr/local/etc/sysmanage/nginx/tls-certificate.conf')"
    printf '%s\n' '# Your TLS certificate for SysManage.  The package wrote this file once' \
        '# and never changes it again: point these two lines at your certificate.' \
        "ssl_certificate     $sm_crt;" "ssl_certificate_key $sm_key;" > '/usr/local/etc/sysmanage/nginx/tls-certificate.conf'
fi
sm_crt=$(sed -n -E "$sm_cert_re" '/usr/local/etc/sysmanage/nginx/tls-certificate.conf' 2>/dev/null | head -n 1)
sm_key=$(sed -n -E "$sm_key_re" '/usr/local/etc/sysmanage/nginx/tls-certificate.conf' 2>/dev/null | head -n 1)
[ -n "$sm_crt" ] || sm_crt='/usr/local/etc/sysmanage/tls/server.crt'
[ -n "$sm_key" ] || sm_key='/usr/local/etc/sysmanage/tls/server.key'
# nginx's proxy secret (2026-12-22): nginx sends it on every request it
# proxies, and the server believes X-SSL-Client-Cert (agent certificates)
# and X-Forwarded-For only from a request carrying it -- any local process
# can reach the server's loopback port, only root and the service can read
# this file.  Made once, then kept.
sm_pa='/usr/local/etc/sysmanage/nginx/agent-mtls-proxy-auth.conf'
if ! grep -Eq '^set [$]sysmanage_proxy_auth "[0-9a-f]{64}";$' "$sm_pa" 2>/dev/null; then
    mkdir -p "$(dirname "$sm_pa")" || true
    sm_pa_hex=$(od -An -N32 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')
    if [ "${#sm_pa_hex}" -eq 64 ] && (umask 077 && printf '%s\n' \
        '# Written by the SysManage package: the nginx proxy secret.  Keep it private.' \
        "set \$sysmanage_proxy_auth \"$sm_pa_hex\";" > "$sm_pa.new") && mv -f "$sm_pa.new" "$sm_pa"; then
        echo '[OK] nginx proxy secret created.'
    else
        rm -f "$sm_pa.new" || true
        echo '[!] Could not create the nginx proxy secret: agent certificates are ignored until it exists.'
    fi
fi
if [ -f "$sm_pa" ]; then
    # /etc/group first: a lookup of a group that does not exist can wait on a
    # network directory (seen on a workstation: getent hung on systemd-userdbd).
    if grep -q '^sysmanage:' /etc/group 2>/dev/null && chgrp sysmanage "$sm_pa" 2>/dev/null; then
        chmod 0640 "$sm_pa" || true
    else
        chmod 0600 "$sm_pa" || true
    fi
fi
# The packaged site file sends the proxy secret (2026-12-23): add only what
# is missing; a second run changes nothing.
sm_site='/usr/local/etc/nginx/sysmanage-nginx.conf'
if [ -f "$sm_site" ] && [ ! -L "$sm_site" ] && grep -q 'X-SSL-Client-Cert' "$sm_site" 2>/dev/null \
    && grep -Eq '^[[:space:]]*include[[:space:]][^;#]*agent-mtls[*][.]conf' "$sm_site" 2>/dev/null; then
    sm_bk_dir="$(dirname "$sm_pa")/site-backups"
    sm_needset=1
    if grep -Eq '^[[:space:]]*set[[:space:]]+[$]sysmanage_proxy_auth[[:space:]]' "$sm_site" 2>/dev/null; then sm_needset=0; fi
    if mkdir -p "$sm_bk_dir" 2>/dev/null && awk -v needset="$sm_needset" 'function n(s, c,   k, i) { k = 0; for (i = 1; i <= length(s); i++) if (substr(s, i, 1) == c) k++; return k }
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
' "$sm_site" > "$sm_bk_dir/.new" 2>/dev/null; then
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
if [ -f '/usr/local/etc/nginx/sysmanage-nginx.conf' ] && ! grep -q 'X-SysManage-Proxy-Auth' '/usr/local/etc/nginx/sysmanage-nginx.conf' 2>/dev/null; then
    echo '[!] /usr/local/etc/nginx/sysmanage-nginx.conf does not send the proxy secret, so the server now'
    echo '    IGNORES agent certificates: with agent certificates Enforced, hosts that'
    echo '    have one are refused.  Add to each proxied location (/api/ and /ws):'
    echo '        proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;'
    echo '    (or take the packaged site file), then reload nginx.'
fi
if [ -f '/etc/sysmanage/certs/ca.crt' ] && [ ! -f '/usr/local/etc/sysmanage/nginx/agent-mtls.conf' ] && [ "$sm_have_nginx" = 1 ]; then
    # Agent mutual TLS: ask agents for their client certificate, advertising
    # only the SysManage CA (browsers are never prompted).  Kept only if nginx
    # accepts it, so a bad CA file can never stop nginx from starting.
    mkdir -p "$(dirname '/usr/local/etc/sysmanage/nginx/agent-mtls.conf')"
    printf '%s\n' '# Written by the SysManage package: agent mutual TLS.' \
        'ssl_verify_client optional_no_ca;' \
        'ssl_client_certificate /etc/sysmanage/certs/ca.crt;' > '/usr/local/etc/sysmanage/nginx/agent-mtls.conf'
    if $sm_nginx -t >/dev/null 2>&1; then
        echo '[OK] nginx will ask agents for their client certificates.'
    else
        # Removed only when IT is what nginx rejects: a fresh install fails
        # the test for want of a TLS certificate, and dropping the snippet
        # then left it out until the next upgrade.
        mv -f '/usr/local/etc/sysmanage/nginx/agent-mtls.conf' '/usr/local/etc/sysmanage/nginx/agent-mtls.conf.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '/usr/local/etc/sysmanage/nginx/agent-mtls.conf.try'
            echo '[!] Agent certificate settings left out of nginx for now.'
        else
            mv -f '/usr/local/etc/sysmanage/nginx/agent-mtls.conf.try' '/usr/local/etc/sysmanage/nginx/agent-mtls.conf'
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
    mkdir -p "$(dirname '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf')"
    if [ -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf' ]; then cp -p '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf' '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'; fi
    printf '%s\n' '# Written by the SysManage package (rewritten on upgrade): post-quantum.' \
        'add_header X-SysManage-TLS-Group $ssl_curve always;' \
        'set $sysmanage_pq_required "";' \
        'if (-f "/var/db/sysmanage/tls/post-quantum-required") { set $sysmanage_pq_required "r"; }' \
        'add_header X-SysManage-PQ-Required $sysmanage_pq_required always;' \
        'set $sysmanage_pq_classical "c";' \
        'if ($ssl_curve ~* "mlkem|^0x11e[bcd]$") { set $sysmanage_pq_classical ""; }' \
        'set $sysmanage_pq_agent "";' \
        'if ($uri ~ "^/(api/agent/|api/(v1/)?host/register|ws(/|$))") { set $sysmanage_pq_agent "a"; }' \
        'set $sysmanage_pq_pass "";' \
        'if ($uri ~ "^/(pq-browser|airgap-repo|airgap-tools)/") { set $sysmanage_pq_pass "p"; }' \
        'set $sysmanage_pq_gate "$sysmanage_pq_required$sysmanage_pq_classical$sysmanage_pq_agent$sysmanage_pq_pass";' \
        'if ($sysmanage_pq_gate = "rca") { rewrite ^ /api/agent/pq-refused?path=$uri? last; }' \
        'set $sysmanage_pq_lang "en";' \
        'if ($http_accept_language ~ "^(ar|de|es|fr|hi|it|ja|ko|nl|pt|ru)") { set $sysmanage_pq_lang $1; }' \
        'if ($http_accept_language ~* "^zh") { set $sysmanage_pq_lang "zh_CN"; }' \
        'if ($http_accept_language ~* "^zh-(tw|hk|mo|hant)") { set $sysmanage_pq_lang "zh_TW"; }' \
        'if ($sysmanage_pq_gate = "rc") { return 302 /pq-browser/$sysmanage_pq_lang.html; }' \
        'set $sysmanage_pq_require "";' \
        'if ($uri ~ "^/api/(v1/)?security/post-quantum/require") { set $sysmanage_pq_require "q"; }' \
        'set $sysmanage_pq_gate "$sysmanage_pq_require$sysmanage_pq_classical";' \
        'if ($sysmanage_pq_gate = "qc") { return 426 "Your browser connected with classical key exchange: use a current browser to require post-quantum.\n"; }' > '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
    if $sm_nginx -t >/dev/null 2>&1; then
        rm -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'
        # A graceful reload, here: the one below runs only when the
        # certificate sits at the packaged path, and many sites keep theirs
        # elsewhere (certbot's live directory, for one).
        $sm_reload >/dev/null 2>&1 || true
    else
        # Is it THIS file nginx rejects?  Test without it.  A fresh install
        # fails for want of a TLS certificate, and dropping the snippet then
        # left a new server with no key-exchange report and no enforcement
        # until its next upgrade (found on FreeBSD 15, 2026-12-10).
        mv -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf' '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try'
            if [ -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev' ]; then
                mv -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev' '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
            else
                echo '[!] Key-exchange report for agents left out of nginx for now.'
            fi
        else
            # Something else (the certificate) fails: keep the new snippet.
            mv -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try' '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
            rm -f '/usr/local/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'
        fi
    fi
fi
if [ "$sm_have_nginx" = 1 ]; then
    # Post-quantum (28.18): can this nginx offer X25519MLKEM768 at all?
    pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*running with ((OpenSSL|LibreSSL) [0-9.]+).*/\1/p' | head -n 1)
    [ -n "$pq_tls" ] || pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*built with ((OpenSSL|LibreSSL) [0-9.]+).*/\1/p' | head -n 1)
    case "$pq_tls" in
        "OpenSSL 3."[5-9]*|"OpenSSL 3."[1-9][0-9]*|"OpenSSL "[4-9]*|"LibreSSL 4."[3-9]*|"LibreSSL "[5-9]*)
            echo "[OK] nginx can offer post-quantum key exchange ($pq_tls)." ;;
        "")
            echo "[!] Could not tell which TLS library nginx uses ($sm_nginx -V)." ;;
        *)
            echo "[!] nginx uses $pq_tls: it CANNOT offer post-quantum key exchange."
            echo '    Every connection stays classical until the operating system or nginx'
            echo '    is upgraded to OpenSSL 3.5+ (or LibreSSL 4.3+).  See the POST-QUANTUM install notes.'
            if [ 'yes' = yes ]; then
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
    echo '    (named in /usr/local/etc/sysmanage/nginx/tls-certificate.conf)'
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
if [ -x '/usr/local/lib/sysmanage-nginx/libexec/takeover.sh' ] && [ -f "$sm_crt" ]; then
    # sysmanage-nginx installed before this server, or before its
    # certificate: it takes ports 80 and 443 now (once only; a no-op after).
    SYSMANAGE_NGINX_FROM_PKG=1 '/usr/local/lib/sysmanage-nginx/libexec/takeover.sh' start || true
fi
# END GENERATED TLS PREFLIGHT

# OpenBAO secrets broker -- install binary, create user, enable + start
# (the sysmanage_openbao rc.d service runs init/unseal in its start_postcmd).
if ! command -v bao >/dev/null 2>&1 && [ ! -x /usr/local/bin/bao ]; then
    pkg install -y openbao >/dev/null 2>&1 || true
    if [ ! -x /usr/local/bin/bao ]; then
        OPENBAO_VERSION="2.5.4"
        # SHA-256 from upstream's checksums-freebsd.txt for this release
        # (installer/openbao/bao-sha256.txt) and our SHA-512 of the same
        # bytes (bao-sha512.txt); an archive that misses either is refused.
        case "$(uname -m)" in
            amd64) BAO_ARCH="x86_64"
                BAO_SHA256="220885ea069e0eade4640b08a64a7b2b471705732354f526c33129e7d919347c"
                BAO_SHA512="60309edcd3ba7bcda0fba1b6e85c9a007ccdecc8434a05ba735fd3464c6d77e38c22bf1f6921df846c4e85bfb8c359d1b13911bbb20fda5de5339e2b86964725" ;;
            arm64|aarch64) BAO_ARCH="arm64"
                BAO_SHA256="e372320f60bd7ebf7b6cd6168ead68837e5961cd6976baf1229bbc7c94cad7a4"
                BAO_SHA512="28d709ba79b2cebd71bacee07aa1418a31eadbd685b99a4b7f89de47b85725adcf1da6f5547dcd4c072fbd4ad32a2253e3335277333dcf0e8c66b186d5d42733" ;;
            *) BAO_ARCH="" ;;
        esac
        if [ -n "$BAO_ARCH" ] && fetch -o /tmp/bao.tgz "https://github.com/openbao/openbao/releases/download/v${OPENBAO_VERSION}/bao_${OPENBAO_VERSION}_Freebsd_${BAO_ARCH}.tar.gz" 2>/dev/null; then
            GOT="$(sha256 -q /tmp/bao.tgz)"
            GOT512="$(sha512 -q /tmp/bao.tgz)"
            if [ "$GOT" = "$BAO_SHA256" ] && [ "$GOT512" = "$BAO_SHA512" ]; then
                tar -xzf /tmp/bao.tgz -C /usr/local/bin bao 2>/dev/null
            else
                echo "[!] OpenBAO download refused: its SHA-256 ($GOT) or SHA-512 ($GOT512) does not match the pinned one."
            fi
        fi
        rm -f /tmp/bao.tgz
    fi
fi
if command -v bao >/dev/null 2>&1 || [ -x /usr/local/bin/bao ]; then
    if ! pw groupshow openbao >/dev/null 2>&1; then pw groupadd openbao -g 9997; fi
    if ! pw usershow openbao >/dev/null 2>&1; then
        pw useradd openbao -u 9997 -g openbao -h - -s /usr/sbin/nologin \
            -d /var/lib/openbao -c "OpenBAO"
    fi
    mkdir -p /var/lib/openbao/data
    chown -R openbao:openbao /var/lib/openbao
    # bao runs as openbao and must read its config (0640).
    chown root:openbao /usr/local/etc/openbao/openbao.hcl
    # Enabled, not started: pkg reaps every process a package script leaves
    # running, so a daemon started here dies when this script ends (found on
    # FreeBSD 14.5 2026-11-05).  Its first start initializes and unseals it.
    # The service is sysmanage_openbao (FreeBSD's own openbao package owns
    # rc.d/openbao).  An older SysManage package enabled it as openbao_enable:
    # moved across, unless FreeBSD's openbao is configured for its own use
    # (its config, /usr/local/etc/openbao.hcl, exists).
    if [ "$(sysrc -n openbao_enable 2>/dev/null)" = YES ] && [ ! -e /usr/local/etc/openbao.hcl ]; then
        sysrc -x openbao_enable >/dev/null 2>&1 || true
    fi
    sysrc sysmanage_openbao_enable=YES >/dev/null 2>&1 || true
else
    echo "[!] OpenBAO ('bao') not installed; install it or set vault.enabled=false."
fi

echo ""
echo "=========================================="
echo "SysManage Server installation complete!"
echo "=========================================="
echo ""
echo "[!] IMPORTANT: Configuration Required"
echo ""
echo "Before starting SysManage, you MUST configure:"
echo ""
echo "1. PostgreSQL Database Connection"
echo "   --------------------------------"
echo "   SysManage requires a PostgreSQL database (version 12+)."
echo ""
echo "   To set up a local database:"
echo "     sysrc postgresql_enable=YES"
echo "     service postgresql initdb"
echo "     service postgresql start"
echo "     su - postgres -c 'createuser sysmanage'"
echo "     su - postgres -c 'createdb sysmanage -O sysmanage'"
echo "     su - postgres -c \"psql -c \\\"ALTER USER sysmanage WITH PASSWORD 'your-password';\\\"\""
echo ""
echo "2. Configuration File"
echo "   ------------------"
echo "   Edit: /usr/local/etc/sysmanage/config.yaml"
echo ""
echo "3. Database Initialization"
echo "   -----------------------"
echo "   Run database migrations (control-plane chains + every tenant database),"
echo "   as root, now and after every upgrade:"
echo "     sysmanage-migrate"
echo ""
echo "4. Start the Services"
echo "   ------------------"
# BEGIN START SERVICES - tests/test_freebsd_post_install_message.py runs this block
# Which nginx to start: on riscv64 / powerpc64le FreeBSD has no package
# repository, so there is no www/nginx and the package depends on
# sysmanage-nginx instead; "service nginx start" would only fail there.
sm_root=${SM_ROOT:-}
sm_takeover=/usr/local/lib/sysmanage-nginx/libexec/takeover.sh
echo "     sysrc sysmanage_enable=YES"
if [ -x "$sm_root/usr/local/sbin/nginx" ]; then
    echo "     sysrc nginx_enable=YES"
fi
echo "     service sysmanage_openbao start"
echo "     service sysmanage start"
if [ -x "$sm_root/usr/local/sbin/nginx" ]; then
    echo "     service nginx start"
    if [ -x "$sm_root$sm_takeover" ]; then
        echo "   (With sysmanage-nginx installed, it serves SysManage instead of nginx:"
        echo "     $sm_takeover start )"
    fi
elif [ -x "$sm_root$sm_takeover" ]; then
    echo "   SysManage is served by sysmanage-nginx (nginx with OpenSSL 3.5):"
    echo "     $sm_takeover start"
else
    echo "   Install nginx (pkg install nginx), then:"
    echo "     sysrc nginx_enable=YES"
    echo "     service nginx start"
fi
# END START SERVICES
echo ""
echo "Log files: /var/log/sysmanage/"

# An upgrade stops the server (the old package's pre-deinstall) and pkg kills
# anything a package script starts, so it cannot be started again from here:
# say so, loudly, or an upgraded server just stays down (found on FreeBSD 15,
# 2026-12-10).  Migrations first: the new code may need the new schema.
if [ "$(sysrc -n sysmanage_enable 2>/dev/null)" = YES ] && ! service sysmanage status >/dev/null 2>&1; then
    echo ""
    echo "=========================================="
    echo "[!] SysManage is NOT RUNNING: the upgrade stopped it."
    echo "    Finish the upgrade, as root:"
    echo "      sysmanage-migrate"
    echo "      service sysmanage start"
    echo "=========================================="
fi
echo ""
# sysmanage-canary (Phase 22.9): its own unprivileged user and a 0600
# config from the example (never overwritten); not enabled until configured.
if ! pw groupshow sysmanage-canary >/dev/null 2>&1; then pw groupadd sysmanage-canary -g 9996; fi
if ! pw usershow sysmanage-canary >/dev/null 2>&1; then
    pw useradd sysmanage-canary -u 9996 -g sysmanage-canary -h - -s /usr/sbin/nologin \
        -d /nonexistent -c "SysManage canary"
fi
if [ ! -e /usr/local/etc/sysmanage-canary.yaml ]; then
    install -m 0600 -o sysmanage-canary -g sysmanage-canary \
        /usr/local/share/sysmanage-canary/sysmanage-canary.yaml.example \
        /usr/local/etc/sysmanage-canary.yaml
fi
echo "Outside watcher: edit /usr/local/etc/sysmanage-canary.yaml, then"
echo "     sysmanage-canary --config /usr/local/etc/sysmanage-canary.yaml --check-config"
echo "     sysrc sysmanage_canary_enable=YES && service sysmanage_canary start"
echo ""
