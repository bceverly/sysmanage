#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# The SysManage server container's entrypoint (ROADMAP 28.26).
#
#   serve (default)  wait for the configuration, PostgreSQL and OpenBAO, run
#                    the migrations of every chain (sysmanage-migrate, as a
#                    deb or rpm upgrade does), then start the server
#   migrate [ARGS]   sysmanage-migrate with ARGS (--status, --dry-run, ...)
#   anything else    run it (a shell, python, ...)
#
# Every start migrates: the migrations are additive and idempotent
# (expand-contract), so a start with nothing to do takes seconds, and an
# upgrade is "pull the new image, start it".  A failed migration still starts
# the server, which then shows which databases are behind -- the packages'
# rule (2026-12-12).  /etc/sysmanage/no-auto-migrate turns it off, as it does
# for the packages.

set -eu

case "${1:-serve}" in
	serve) ;;
	migrate)
		shift
		exec /usr/local/bin/sysmanage-migrate "$@" ;;
	*)
		exec "$@" ;;
esac

python /usr/local/lib/sysmanage-container/wait_for.py services

if [ -f /etc/sysmanage/no-auto-migrate ]; then
	echo "[!] /etc/sysmanage/no-auto-migrate: databases NOT migrated."
	echo "    Run: docker compose exec sysmanage sysmanage-migrate"
elif /usr/local/bin/sysmanage-migrate; then
	echo "[OK] Databases migrated."
else
	echo "[!] The migration FAILED; the server starts anyway and shows which"
	echo "    databases are behind.  Fix the cause, then restart the container."
fi

cd /opt/sysmanage
exec python -m backend.main
