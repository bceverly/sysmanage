#!/usr/bin/env bash
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

set -e

LOGFILE="/tmp/sysmanage-server-install.log"
exec >> "$LOGFILE" 2>&1

echo "=== SysManage Server Installation ==="
echo "Date: $(date)"
echo "Architecture: $(uname -m)"
echo "System python3: $(command -v python3 || echo none)"

cd /usr/local/lib/sysmanage

# The new environment is built beside the current one (.venv.new) and
# swapped in only when complete (2026-11-24): deleting .venv first left no
# server at all when pip could not reach PyPI.
rm -rf .venv.new

echo "Creating virtual environment..."
ACTUAL_ARCH=$(sysctl -n machdep.cpu.brand_string | grep -q "Apple" && echo "arm64" || uname -m)
echo "Detected architecture: $ACTUAL_ARCH"

# The server's Python (ROADMAP 28.18): 3.11+ AND linked to OpenSSL 3.5+ or
# LibreSSL 4.3+, so its outbound connections (license, engine downloads,
# federation) negotiate post-quantum key exchange.  Apple's and python.org's
# Pythons do not qualify, so the helper installs a pinned, sha256-verified
# Python under /usr/local/lib/sysmanage/python and prints the one to use.
# Without it (offline), a system python3 3.11+ still runs the server, with
# classical outbound connections, rather than leaving no server at all.
RUN=""
if [ "$ACTUAL_ARCH" = "arm64" ]; then
	echo "Apple Silicon detected - forcing ARM64 architecture"
	export ARCHFLAGS="-arch arm64"
	export _PYTHON_HOST_PLATFORM="macosx-11.0-arm64"
	RUN="arch -arm64"
fi
if ! SERVER_PY="$($RUN /bin/sh ./installer/python/install-python-macos.sh)"; then
	SERVER_PY="$(command -v python3 || true)"
	if [ -n "$SERVER_PY" ] && "$SERVER_PY" -c "import sys; sys.exit(sys.version_info < (3, 11))"; then
		echo "WARNING: no post-quantum capable Python could be installed; using $SERVER_PY." >&2
		echo "  SysManage's outbound connections stay classical until it is reinstalled." >&2
	else
		echo "ERROR: SysManage needs Python 3.11 or newer; see the messages above." >&2
		exit 1
	fi
fi
echo "Server Python: $SERVER_PY"
"$SERVER_PY" -I -c "import ssl; print('Server TLS library:', ssl.OPENSSL_VERSION)" || true
$RUN "$SERVER_PY" -m venv .venv.new
# Exactly the locked files (requirements-lock.txt: every platform's wheels,
# PyPI's SHA-256 checked on download, then our SHA-512 by
# requirements_lock.py verify), installed from that folder alone, as the
# Linux packages do (Scorecard Pinned-Dependencies, 2026-12-22).  Offline:
# PIP_NO_INDEX=1 PIP_FIND_LINKS=<folder of wheels>.
PINNED=$(mktemp -d /var/tmp/sysmanage-wheels.XXXXXX)
# Intel Macs: argon2-cffi-bindings, bcrypt, cbor2 and cryptography publish no
# x86_64 macOS wheel at the locked versions, so pip builds them from their
# (hash-checked) source, and their build tools come from the index.  Every
# installed package is still held to the lock's hashes.
NO_INDEX="--no-index"
[ "$ACTUAL_ARCH" = "x86_64" ] && NO_INDEX=""
# The air-gap media's wheel set for this processor (their install.sh puts it
# here, beside the pinned Python): used instead of PyPI, every file still
# held to both digests below.
MEDIA_WHEELS=/usr/local/lib/sysmanage/installer/wheels
SOURCE=""
if [ -d "$MEDIA_WHEELS" ]; then
	echo "Installing the Python dependencies from $MEDIA_WHEELS (offline)"
	SOURCE="--no-index --find-links $MEDIA_WHEELS"
	NO_INDEX="--no-index"
fi
# Intel Macs, offline: the media carries the x86_64 wheels SysManage built
# where PyPI has none (installer/macos-wheels/build.sh), with their published
# digests (requirements-lock-selfbuilt.txt); airgap_wheels.py extend adds them
# to the lock, for projects the lock pins at those versions only.
LOCK=requirements-lock.txt
install_requirements() {
	[ -f requirements-lock.txt ] || { echo "ERROR: requirements-lock.txt is missing from the package." >&2; return 1; }
	if [ -n "$SOURCE" ] && [ -f "$MEDIA_WHEELS/requirements-lock-selfbuilt.txt" ]; then
		echo "Adding the digests of the wheels SysManage built for this processor"
		LOCK=$(mktemp /var/tmp/sysmanage-lock.XXXXXX)
		$RUN ./.venv.new/bin/python -I scripts/airgap_wheels.py extend requirements-lock.txt \
			"$MEDIA_WHEELS/requirements-lock-selfbuilt.txt" "$LOCK" || return 1
	fi
	# shellcheck disable=SC2086  # SOURCE is empty or several options
	$RUN ./.venv.new/bin/pip download --quiet --require-hashes $SOURCE -d "$PINNED" -r "$LOCK" &&
		$RUN ./.venv.new/bin/python -I scripts/requirements_lock.py verify "$PINNED" "$LOCK" &&
		$RUN ./.venv.new/bin/pip install --quiet --require-hashes $NO_INDEX --find-links "$PINNED" -r "$LOCK"
}
install_requirements
rm -rf "$PINNED"
[ "$LOCK" = requirements-lock.txt ] || rm -f "$LOCK"

if [ -x .venv.new/bin/python ] && ./.venv.new/bin/python -c "import fastapi, sqlalchemy" 2>/dev/null; then
	rm -rf .venv
	mv .venv.new .venv
	# A venv records its own path in every console script's #! line and in
	# activate: built as .venv.new and moved, pip, alembic and uvicorn under
	# .venv/bin still named .venv.new and did not run (air-gap lab, 2026-12-22).
	for f in .venv/bin/*; do
		[ -f "$f" ] && [ ! -L "$f" ] && grep -qI "$PWD/.venv.new" "$f" 2>/dev/null || continue
		sed "s|$PWD/\.venv\.new|$PWD/.venv|g" "$f" > "$f.tmp" && cat "$f.tmp" > "$f" && rm -f "$f.tmp"
	done
else
	rm -rf .venv.new
	echo "ERROR: the Python dependencies could not be installed; the previous environment (if any) is kept." >&2
fi

if [ ! -f "/etc/sysmanage.yaml" ]; then
	echo "Creating example configuration..."
	cp /usr/local/etc/sysmanage/sysmanage.yaml.example /etc/sysmanage.yaml.example
	chmod 600 /etc/sysmanage.yaml.example
	# Generate this install's secrets (Lucky 13 #12) into the copy the admin
	# turns into /etc/sysmanage.yaml.
	( cd /usr/local/lib/sysmanage && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m backend.config.install_secrets --apply /etc/sysmanage.yaml.example ) || true
	echo "IMPORTANT: Configure /etc/sysmanage.yaml before starting the service"
fi
# Size the database connection pool for THIS machine (Phase 22.2): adds a
# commented database_pool block only if the config has none -- an
# administrator's own values are never touched.
# (Into the example when no config exists yet, so the copy the admin makes
# already carries it.)
SIZED_CONFIG=/etc/sysmanage.yaml
[ -f "$SIZED_CONFIG" ] || SIZED_CONFIG=/etc/sysmanage.yaml.example
( cd /usr/local/lib/sysmanage && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m backend.persistence.pool_sizing --apply "$SIZED_CONFIG" ) || true

chown -R root:wheel /usr/local/lib/sysmanage
chown -R root:wheel /var/lib/sysmanage
chown -R root:wheel /var/log/sysmanage

# The restart watcher behind "Restart SysManage now" in the UI: launchd runs
# the root-owned helper when the server writes its request file, and the
# helper restarts com.sysmanage.server from outside the server's process
# tree.  It does nothing until asked.
if [ -f /Library/LaunchDaemons/com.sysmanage.restart.plist ]; then
	chown root:wheel /Library/LaunchDaemons/com.sysmanage.restart.plist /usr/local/sbin/sysmanage-restart-helper
	chmod 644 /Library/LaunchDaemons/com.sysmanage.restart.plist
	launchctl unload /Library/LaunchDaemons/com.sysmanage.restart.plist 2>/dev/null || true
	launchctl load /Library/LaunchDaemons/com.sysmanage.restart.plist 2>/dev/null || true
fi

# OpenBAO secrets broker -- provision the static prebuilt binary (or Homebrew
# package), then load the LaunchDaemon and initialize/unseal.
echo "Provisioning OpenBAO..."
if ! command -v bao >/dev/null 2>&1 && [ ! -x /usr/local/bin/bao ]; then
	if command -v brew >/dev/null 2>&1; then
		brew install openbao >/dev/null 2>&1 || true
	fi
	if [ ! -x /usr/local/bin/bao ] && ! command -v bao >/dev/null 2>&1; then
		OPENBAO_VERSION="2.5.4"
		# SHA-256 from upstream's checksums-darwin.txt for this release
		# (installer/openbao/bao-sha256.txt) and our SHA-512 of the same
		# bytes (bao-sha512.txt); an archive that misses either is refused.
		case "$(uname -m)" in
			arm64) BAO_ARCH="arm64"
				BAO_SHA256="7cce0f8d6a45f277562b7fe6bcd064488446ebe09ad329ee5aaa91c221597fba"
				BAO_SHA512="578adacead8838bb6fd080d41d07dc604517f9f2dc8744c2a4a343da8f4bfb54980223f84382e5f4c74d488a46737d021fa362e4f0690ae743300e9a1ead5046" ;;
			x86_64) BAO_ARCH="x86_64"
				BAO_SHA256="1c307bb1fa7fe2c9063f298908b815f093d1c91f82560b880f8cfadc74a29bdc"
				BAO_SHA512="5e4e2cae4fe192685f9241ec6c76a6a9f68f0b62c102ee8e9e05ff6947f2c0e20d1e96954cae26cf31ae40314b23ce856a83fc85568a3f30bfeb824c7f8d0b76" ;;
			*) BAO_ARCH="" ;;
		esac
		if [ -n "$BAO_ARCH" ]; then
			URL="https://github.com/openbao/openbao/releases/download/v${OPENBAO_VERSION}/bao_${OPENBAO_VERSION}_Darwin_${BAO_ARCH}.tar.gz"
			if curl -fsSL "$URL" -o /tmp/bao.tgz 2>/dev/null; then
				GOT="$(shasum -a 256 /tmp/bao.tgz | awk '{print $1}')"
				GOT512="$(shasum -a 512 /tmp/bao.tgz | awk '{print $1}')"
				if [ "$GOT" = "$BAO_SHA256" ] && [ "$GOT512" = "$BAO_SHA512" ]; then
					mkdir -p /usr/local/bin
					tar -xzf /tmp/bao.tgz -C /usr/local/bin bao 2>/dev/null
				else
					echo "[WARNING] OpenBAO download refused: its SHA-256 ($GOT) or SHA-512 ($GOT512) does not match the pinned one."
				fi
			fi
			rm -f /tmp/bao.tgz
		fi
	fi
fi
if command -v bao >/dev/null 2>&1 || [ -x /usr/local/bin/bao ]; then
	mkdir -p /var/lib/openbao/data /usr/local/etc/openbao
	chown -R root:wheel /var/lib/openbao
	launchctl load /Library/LaunchDaemons/com.sysmanage.openbao.plist 2>/dev/null || true
	/usr/bin/python3 /usr/local/lib/sysmanage/scripts/openbao_init_unseal.py \
		--addr http://127.0.0.1:8200 --keyfile /var/lib/openbao/init.json \
		--app-token-file /etc/sysmanage/openbao-token 2>/dev/null \
		|| echo "[WARNING] OpenBAO init/unseal did not complete; check /var/log/openbao.log"
else
	echo "[WARNING] OpenBAO ('bao') not installed; install it or set vault.enabled=false."
fi

# nginx is REQUIRED, not optional.  The backend serves no static files, so
# without nginx there is no web console at all -- only a loopback API.  This
# used to say "[INFO] nginx not installed - will need to be installed
# separately" and carry on, which left a macOS install reporting success with an
# unreachable console.
#
# The Homebrew prefix is DETECTED, not assumed: Apple Silicon uses
# /opt/homebrew while Intel uses /usr/local.  Hardcoding /usr/local meant that
# on every Apple Silicon Mac the config was written to a directory that does not
# exist, the script printed a warning, and nothing served the console.
echo "Setting up nginx (required - it serves the web console)..."

BREW_PREFIX=""
if command -v brew >/dev/null 2>&1; then
	BREW_PREFIX="$(brew --prefix 2>/dev/null || true)"
fi
[ -n "$BREW_PREFIX" ] || BREW_PREFIX="/usr/local"

# sysmanage-nginx (nginx with OpenSSL 3.5, built by SysManage): what an
# air-gapped Mac has, from the air-gap media (their install.sh unpacks it
# before this package), as there is no Homebrew there.  It serves the same
# site file, from /usr/local/etc/nginx/servers, under launchd.
SM_NGINX=/usr/local/lib/sysmanage-nginx
if [ -x "$SM_NGINX/sbin/nginx" ] && [ -x "$SM_NGINX/libexec/enable-macos.sh" ]; then
	echo "✓ sysmanage-nginx present ($SM_NGINX) - configuring"
	mkdir -p /usr/local/etc/nginx/servers
	cp /usr/local/etc/sysmanage/sysmanage-nginx.conf /usr/local/etc/nginx/servers/sysmanage-nginx.conf
	"$SM_NGINX/libexec/enable-macos.sh" || echo "[WARNING] sysmanage-nginx did not start; see /var/log/sysmanage-nginx/"
elif ! command -v nginx >/dev/null 2>&1; then
	if command -v brew >/dev/null 2>&1; then
		echo "  nginx not found - installing via Homebrew..."
		brew install nginx >/dev/null 2>&1 || true
	fi
fi

if [ -x "$SM_NGINX/sbin/nginx" ] && [ -x "$SM_NGINX/libexec/enable-macos.sh" ]; then
	:
elif command -v nginx >/dev/null 2>&1; then
	echo "✓ nginx present - configuring"
	# Only the nginx CONFIG DIRECTORY moves with the Homebrew prefix
	# (/opt/homebrew on Apple Silicon, /usr/local on Intel).  The config's
	# own paths are NOT rewritten: this .pkg installs to fixed absolute
	# locations on both architectures -- the frontend is always
	# /usr/local/lib/sysmanage/frontend/dist and the TLS material always
	# /usr/local/etc/sysmanage/tls -- so rewriting them to $BREW_PREFIX would
	# point nginx at directories that do not exist on Apple Silicon.
	NGINX_CONF_DIR="${BREW_PREFIX}/etc/nginx/servers"
	mkdir -p "$NGINX_CONF_DIR"
	cp /usr/local/etc/sysmanage/sysmanage-nginx.conf \
		"$NGINX_CONF_DIR/sysmanage-nginx.conf"
	echo "✓ nginx configuration installed to $NGINX_CONF_DIR/"
	echo "  Apply with: brew services restart nginx"
else
	# Loud and specific.  Do NOT pretend the install succeeded: without nginx
	# the console cannot be reached at all.
	echo "[ERROR] nginx is REQUIRED and could not be installed automatically."
	echo "        SysManage serves its web console THROUGH nginx - the API on"
	echo "        127.0.0.1:8080 does not serve the UI."
	echo "        Install it and re-run this step:"
	echo "            brew install nginx"
	echo "            sudo cp /usr/local/etc/sysmanage/sysmanage-nginx.conf \\"
	echo "                 \"\$(brew --prefix)/etc/nginx/servers/\""
	echo "            brew services restart nginx"
fi

echo ""
echo "Installation complete!"
echo ""
echo "Next steps:"
if ! command -v psql >/dev/null 2>&1; then
	echo "1. Install PostgreSQL: brew install postgresql@16"
	echo "2. Start PostgreSQL: brew services start postgresql@16"
	echo "3. Create database: createdb sysmanage"
fi
echo "4. Copy and configure: cp /etc/sysmanage.yaml.example /etc/sysmanage.yaml"
echo "5. Run migrations (chains + per-tenant): cd /usr/local/lib/sysmanage && \\"
echo "     .venv/bin/python scripts/sysmanage_migrate.py"
# BEGIN GENERATED TLS MESSAGE - edit scripts/render_nginx_configs.py
echo '====================================================================='
echo 'TLS CERTIFICATE - REQUIRED BEFORE THE SERVER WILL SERVE ANYTHING'
echo '====================================================================='
echo 'SysManage serves everything on port 443, and nginx will REFUSE TO START'
echo 'until a certificate is in place.  That is deliberate: a management console'
echo 'must not come up in cleartext because a certificate was missing, and a'
echo 'certificate a package generated for you is one no agent would trust anyway'
echo '(agents verify by default).'
echo ''
echo 'Install your certificate and private key at:'
echo '  /usr/local/etc/sysmanage/tls/server.crt'
echo '  /usr/local/etc/sysmanage/tls/server.key'
echo ''
echo 'Or point nginx somewhere else by editing these two lines in:'
echo '  /usr/local/etc/sysmanage/nginx/tls-certificate.conf'
echo ''
echo '  ssl_certificate     /usr/local/etc/sysmanage/tls/server.crt;'
echo '  ssl_certificate_key /usr/local/etc/sysmanage/tls/server.key;'
echo ''
echo 'Getting a certificate:'
echo '  certbot certonly --standalone -d your-server.example.com'
echo '  (then point the two lines above at /etc/letsencrypt/live/<name>/'
echo '   fullchain.pem and privkey.pem)'
echo ''
echo 'Check it before starting:'
echo '  nginx -t'
echo ''
echo 'Agents then need outbound 443 to this host and nothing else.  If you are'
echo 'only developing, set `dev_mode: true` in the server configuration instead:'
echo 'that skips nginx entirely and serves the UI and API directly.'
echo ''
echo '====================================================================='
echo 'POST-QUANTUM KEY EXCHANGE - FINISHING THE MOVE'
echo '====================================================================='
echo 'Traffic recorded today can be decrypted once a large quantum computer'
echo 'exists, unless its key exchange was post-quantum.  SysManage starts out'
echo 'ALLOWING classical connections, so no agent is cut off by an upgrade, and'
echo 'warns on every page until every host is post-quantum.  To finish:'
echo ''
echo '1. Check that this server can offer it:'
echo '     nginx -V'
echo '   It needs OpenSSL 3.5 or later (or LibreSSL 4.3 or later).  An older one'
echo '   cannot offer post-quantum key exchange to anyone: upgrade the operating'
echo '   system or nginx first.  The check below says which this host has.'
echo '2. Upgrade the agents until the Key exchange column in the Hosts list says'
echo '   Post-quantum for every host and the warning banner turns green.'
echo '3. Settings -> Configuration -> Refuse classical connections.  Do it from a'
echo '   current browser: the server refuses the change from a classical one.'
# END GENERATED TLS MESSAGE
# BEGIN GENERATED TLS PREFLIGHT - edit scripts/render_nginx_configs.py
# Which nginx serves SysManage (28.18): sysmanage-nginx where it is
# installed (this OS's own nginx cannot offer post-quantum key exchange),
# else the system's.
sm_nginx=nginx
sm_reload='nginx -s reload'
if [ -x '/nonexistent/sysmanage-nginx' ]; then
    sm_nginx='/nonexistent/sysmanage-nginx -c /nonexistent'
    sm_reload='true'
fi
sm_have_nginx=0
if [ -x '/nonexistent/sysmanage-nginx' ] || command -v nginx >/dev/null 2>&1; then sm_have_nginx=1; fi
# Where nginx listens (2026-12-11): `http2 on;` only when every nginx that
# may read this site has it (1.25.1+) -- a system nginx still serves it until
# sysmanage-nginx takes the ports -- else the listen-line flag, which every
# nginx since 1.9.5 reads.  No nginx yet: the form every nginx reads.
sm_h2=listen
for sm_bin in nginx '/nonexistent/sysmanage-nginx'; do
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
    sm_crt=$(sed -n -E "$sm_cert_re" '/usr/local/etc/nginx/servers/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
    sm_key=$(sed -n -E "$sm_key_re" '/usr/local/etc/nginx/servers/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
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
sm_site='/usr/local/etc/nginx/servers/sysmanage-nginx.conf'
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
if [ -f '/usr/local/etc/nginx/servers/sysmanage-nginx.conf' ] && ! grep -q 'X-SysManage-Proxy-Auth' '/usr/local/etc/nginx/servers/sysmanage-nginx.conf' 2>/dev/null; then
    echo '[!] /usr/local/etc/nginx/servers/sysmanage-nginx.conf does not send the proxy secret, so the server now'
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
        'if (-f "/var/lib/sysmanage/tls/post-quantum-required") { set $sysmanage_pq_required "r"; }' \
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
            if [ 'no' = yes ]; then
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
if [ -x '/nonexistent/sysmanage-nginx' ] && [ -f "$sm_crt" ]; then
    # sysmanage-nginx installed before this server, or before its
    # certificate: it takes ports 80 and 443 now (once only; a no-op after).
    '/nonexistent/sysmanage-nginx' start || true
fi
# END GENERATED TLS PREFLIGHT
echo ''
echo "6. Load LaunchDaemon: sudo launchctl load /Library/LaunchDaemons/com.sysmanage.server.plist"
if ! command -v nginx >/dev/null 2>&1; then
	echo "7. Install nginx: brew install nginx"
	echo "8. Configure nginx: cp /usr/local/etc/sysmanage/sysmanage-nginx.conf /usr/local/etc/nginx/servers/"
	echo "9. Start nginx: brew services start nginx"
else
	echo "7. Restart nginx: brew services restart nginx"
fi
