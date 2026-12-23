#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# The SysManage nginx container's entrypoint (ROADMAP 28.26).
#
#   serve (default)          record `nginx -V` for the server, add agent
#                            mutual TLS once the SysManage CA exists, and run
#                            nginx in the foreground
#   health                   exit 0 when nginx completes a TLS handshake
#   self-signed NAME [-f]    make a self-signed certificate for NAME (testing:
#                            agents verify the certificate by default)
#   install-cert             install your certificate chain and key, read as
#                            PEM from standard input (container/setup.sh)
#
# The certificate is never made on its own: a management console must not
# come up on a certificate nobody chose, the packages' rule.  Without one
# nginx is not started and this says what to do.

set -eu

NGINX=/usr/lib/sysmanage-nginx/sbin/nginx
CONF=/etc/sysmanage-nginx/nginx.conf
TLS=/etc/sysmanage/tls
CA=/etc/sysmanage/certs/ca.crt
MTLS=/etc/sysmanage/nginx/agent-mtls.conf
RECORD=/run/sysmanage-nginx/nginx-V
# nginx's proxy secret (2026-12-22): made once in the nginx-run volume, which
# the server reads through nginx's group, and copied beside the agent snippet
# where the site's agent-mtls*.conf include picks it up.
SECRET=/run/sysmanage-nginx/agent-mtls-proxy-auth.conf
SECRET_INCLUDE=/etc/sysmanage/nginx/agent-mtls-proxy-auth.conf

nginx_ok() { "$NGINX" -c "$CONF" -t -q 2>/dev/null; }

# Agent mutual TLS: ask agents for their client certificate, advertising only
# the SysManage CA (browsers are never prompted).  Kept only if nginx takes
# it, so a bad CA file can never stop nginx -- the packages' preflight.
add_agent_mtls() {
	[ -f "$CA" ] && [ ! -f "$MTLS" ] || return 0
	printf '%s\n' '# Written by the SysManage container image: agent mutual TLS.' \
		'ssl_verify_client optional_no_ca;' \
		"ssl_client_certificate $CA;" > "$MTLS"
	if nginx_ok; then
		echo "sysmanage-nginx: asking agents for their client certificates"
		return 0
	fi
	rm -f "$MTLS"
	echo "sysmanage-nginx: [!] $CA was not accepted; agent certificates left out"
	return 1
}

# The server believes X-SSL-Client-Cert and X-Forwarded-For only from a
# request carrying this secret: the server's port is on the loopback of the
# namespace the two containers share.
proxy_secret() {
	if ! grep -Eq '^set [$]sysmanage_proxy_auth "[0-9a-f]{64}";$' "$SECRET" 2>/dev/null; then
		hex=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
		[ "${#hex}" -eq 64 ] || { echo "sysmanage-nginx: [!] no proxy secret" >&2; return 0; }
		(umask 027 && printf '%s\n' '# Written by the SysManage nginx image: the proxy secret.' \
			"set \$sysmanage_proxy_auth \"$hex\";" > "$SECRET.new") && mv -f "$SECRET.new" "$SECRET"
	fi
	chmod 0640 "$SECRET"
	(umask 077 && cp "$SECRET" "$SECRET_INCLUDE.new") && mv -f "$SECRET_INCLUDE.new" "$SECRET_INCLUDE"
}

# The server makes its CA at its first start, after nginx is up: add mutual
# TLS then and reload, once.
watch_for_ca() {
	while [ ! -f "$CA" ]; do sleep 10; done
	if add_agent_mtls; then
		"$NGINX" -c "$CONF" -s reload
	fi
}

self_signed() {
	name=${1:-}
	[ -n "$name" ] || { echo "usage: self-signed NAME [-f]" >&2; exit 2; }
	if [ -f "$TLS/server.crt" ] && [ "${2:-}" != "-f" ]; then
		echo "A certificate is already installed; add -f to replace it." >&2
		exit 1
	fi
	case "$name" in
		*[!0-9.]*) san="DNS:$name" ;;
		*) san="IP:$name" ;;
	esac
	umask 077
	openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
		-days 825 -subj "/CN=$name" -addext "subjectAltName=$san" \
		-keyout "$TLS/server.key" -out "$TLS/server.crt" 2>/dev/null
	chmod 0644 "$TLS/server.crt"
	echo "Self-signed certificate for $name installed.  Agents must trust it:"
	openssl x509 -in "$TLS/server.crt" -noout -fingerprint -sha256
}

# The certificate chain and its key arrive on standard input as PEM (cat
# fullchain.pem privkey.pem | ... install-cert): the files on the host are
# usually readable by their owner only, whom this container does not know.
install_cert() {
	umask 077
	work=$(mktemp -d)
	awk -v crt="$work/crt" -v key="$work/key" '
		/^-----BEGIN .*PRIVATE KEY-----/ { inkey = 1 }
		{ print > (inkey ? key : crt) }
		/^-----END .*PRIVATE KEY-----/ { inkey = 0 }'
	if [ ! -s "$work/crt" ] || [ ! -s "$work/key" ]; then
		rm -rf "$work"
		echo "install-cert: expected a certificate and its private key (PEM) on standard input" >&2
		exit 1
	fi
	cert_key=$(openssl x509 -in "$work/crt" -noout -pubkey) || { rm -rf "$work"; exit 1; }
	key_key=$(openssl pkey -in "$work/key" -pubout) || { rm -rf "$work"; exit 1; }
	if [ "$cert_key" != "$key_key" ]; then
		rm -rf "$work"
		echo "install-cert: the key does not belong to the certificate" >&2
		exit 1
	fi
	mv -f "$work/key" "$TLS/server.key"
	chmod 0644 "$work/crt"
	mv -f "$work/crt" "$TLS/server.crt"
	rm -rf "$work"
	echo "Certificate installed:"
	openssl x509 -in "$TLS/server.crt" -noout -subject -enddate
}

health() {
	printf '' | timeout 5 openssl s_client -connect 127.0.0.1:443 \
		-servername localhost >/dev/null 2>&1
}

case "${1:-serve}" in
	serve) ;;
	health) health; exit $? ;;
	self-signed) shift; self_signed "$@"; exit 0 ;;
	install-cert) install_cert; exit 0 ;;
	*) exec "$@" ;;
esac

# The server reads which TLS library serves it from here (it has no nginx of
# its own to ask): the post-quantum banner and the new-installation defaults.
if [ -d "$(dirname "$RECORD")" ]; then
	"$NGINX" -V > "$RECORD.new" 2>&1 && mv -f "$RECORD.new" "$RECORD" || true
fi

if [ ! -f "$TLS/server.crt" ] || [ ! -f "$TLS/server.key" ]; then
	cat >&2 <<'EOF'
sysmanage-nginx: NO TLS CERTIFICATE - nginx is not started.
  SysManage serves everything over HTTPS and never makes a certificate on
  its own.  Install yours (from the directory with compose.yaml):
      ./setup.sh --cert /path/to/fullchain.pem --key /path/to/privkey.pem
  or, only to try SysManage out, a self-signed one:
      ./setup.sh --self-signed sysmanage.example.com
  Then: docker compose up -d
EOF
	sleep 60
	exit 1
fi

proxy_secret
if [ -f "$CA" ]; then
	add_agent_mtls || true
else
	watch_for_ca &
fi
exec "$NGINX" -c "$CONF" -g 'daemon off;'
