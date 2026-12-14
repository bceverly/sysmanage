#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# First run of SysManage with Docker Compose (ROADMAP 28.26).  Run it in the
# directory holding compose.yaml:
#
#   ./setup.sh --self-signed NAME          try SysManage out (agents must be
#                                          told to trust the certificate)
#   ./setup.sh --cert FULLCHAIN --key KEY  your certificate (PEM files)
#   ./setup.sh                             only .env and the secrets
#
# It is safe to run again: what exists is kept.  It writes
#   .env                      from .env.example
#   secrets/db_password       the database password      } random, 0600,
#   secrets/admin_password    the recovery admin password } never printed
# and installs the certificate into the nginx-tls volume.  Read the admin
# password yourself when you sign in for the first time:
#   cat secrets/admin_password

set -eu

cd "$(dirname "$0")"

usage() {
	sed -n 's/^#   \(\.\/setup\.sh.*\)/\1/p' "$0" >&2
	exit 2
}

SELF_SIGNED=""
CERT=""
KEY=""
while [ $# -gt 0 ]; do
	case "$1" in
		--self-signed) [ $# -ge 2 ] || usage; SELF_SIGNED=$2; shift 2 ;;
		--cert) [ $# -ge 2 ] || usage; CERT=$2; shift 2 ;;
		--key) [ $# -ge 2 ] || usage; KEY=$2; shift 2 ;;
		*) usage ;;
	esac
done
if [ -n "$CERT$KEY" ] && { [ -z "$CERT" ] || [ -z "$KEY" ]; }; then
	echo "setup.sh: --cert and --key go together" >&2
	exit 2
fi
if [ -n "$SELF_SIGNED" ] && [ -n "$CERT" ]; then
	echo "setup.sh: choose --self-signed or --cert/--key, not both" >&2
	exit 2
fi

if [ ! -f .env ]; then
	cp .env.example .env
	echo "Wrote .env (edit it to pin SYSMANAGE_VERSION and set SYSMANAGE_ADMIN_EMAIL)."
fi

# 32 random letters and digits: no character any YAML, URL or shell layer
# could misread.
secret() {
	LC_ALL=C tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32
}

umask 077
mkdir -p secrets
for name in db_password admin_password; do
	if [ ! -s "secrets/$name" ]; then
		secret > "secrets/$name"
		echo "Wrote secrets/$name (random; not shown)."
	fi
done

if [ -n "$SELF_SIGNED" ]; then
	docker compose run --rm --no-deps nginx self-signed "$SELF_SIGNED"
elif [ -n "$CERT" ]; then
	cat "$CERT" "$KEY" | docker compose run --rm --no-deps -T nginx install-cert
fi

cat <<'EOF'

Next:
  docker compose up -d
  docker compose ps            (wait for sysmanage to be healthy)
Sign in at https://<this host>/ as SYSMANAGE_ADMIN_EMAIL (from .env) with
the password in secrets/admin_password.
EOF
