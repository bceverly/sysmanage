#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Initialize OpenBAO once and keep it unsealed (ROADMAP 28.26): the compose
# stack's openbao-unseal service, run as root in the server image.
#
# It is the packages' own helper (scripts/openbao_init_unseal.py, the
# sysmanage-openbao-init unit of the deb and rpm), pointed at the openbao
# service:
#   * first run: initialize with one key share; the unseal key and root token
#     go to /var/lib/openbao-keys/init.json (root, 0600) -- a volume only this
#     service mounts, never the server's or nginx's;
#   * every run: unseal if sealed, make sure the kv-v2 mount exists, and write
#     the server's token to /etc/sysmanage/openbao-token (root:sysmanage,
#     0640), where the server reads it;
#   * nothing secret is printed, here or by the helper.
# OpenBAO starts sealed after every restart of its container, so this keeps
# watching and unseals it again.

set -eu

ADDR=${BAO_ADDR:-http://openbao:8200}
KEYS=${SYSMANAGE_OPENBAO_KEYFILE:-/var/lib/openbao-keys/init.json}
TOKEN=${SYSMANAGE_OPENBAO_TOKEN_FILE:-/etc/sysmanage/openbao-token}
EVERY=${SYSMANAGE_UNSEAL_INTERVAL:-15}

umask 077

init_unseal() {
	python /opt/sysmanage/scripts/openbao_init_unseal.py --addr "$ADDR" \
		--keyfile "$KEYS" --app-token-file "$TOKEN" --app-token-owner sysmanage
}

ready() {
	python /usr/local/lib/sysmanage-container/wait_for.py openbao-ready
}

until init_unseal; do
	echo "openbao-unseal: OpenBAO not ready; trying again in ${EVERY}s"
	sleep "$EVERY"
done
while sleep "$EVERY"; do
	if ! ready; then
		echo "openbao-unseal: OpenBAO is sealed or its token is missing; unsealing"
		init_unseal || echo "openbao-unseal: not yet; trying again in ${EVERY}s"
	fi
done
