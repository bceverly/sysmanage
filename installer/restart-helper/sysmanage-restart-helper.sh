#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# sysmanage-restart-helper: restart SysManage when an administrator asked
# for it from the UI ("Restart SysManage now" on the engine-update banner).
#
# The server never restarts itself and holds no sudo / doas.  It writes a
# request file in its own state directory; a root-side watcher runs this
# script outside the server's process tree:
#   systemd   sysmanage-restart.path -> sysmanage-restart.service
#   macOS     the com.sysmanage.restart LaunchDaemon (WatchPaths)
#   FreeBSD   /usr/local/etc/cron.d/sysmanage-restart (every minute)
#   OpenBSD, NetBSD, Alpine   root's crontab (every minute; --install-cron)
#
# Nothing in the file is trusted or even read.  The request is refused (and
# the file removed, so a path watcher does not fire again) when it is a
# symlink, not a regular file, not owned by the server's account, or older
# than ten minutes.  Otherwise the file is removed FIRST and then the
# sysmanage service -- that fixed name only -- is restarted.  Everything is
# logged to syslog (and the journal) under the tag sysmanage-restart.
#
# Usage:
#   sysmanage-restart-helper [REQUEST_FILE [OWNER]]
#   sysmanage-restart-helper --install-cron | --remove-cron
# REQUEST_FILE and OWNER come from the root-owned watcher definition; the
# defaults below match each package.

PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/pkg/sbin:/usr/pkg/bin
export PATH
umask 077

TAG=sysmanage-restart
MAX_AGE_MINUTES=10
SELF=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")

log() {
	logger -t "$TAG" -p daemon.notice -- "$*" 2>/dev/null
	echo "$TAG: $*"
}

os=$(uname -s)

default_request() {
	case "$os" in
	OpenBSD) echo /var/db/sysmanage/restart-request ;;
	*) echo /var/lib/sysmanage/restart-request ;;
	esac
}

# The account the server runs as, so the request can only have come from it
# (or from root).
default_owner() {
	case "$os" in
	Darwin) echo root ;;
	OpenBSD)
		# The ports-tree rc runs it as _sysmanage; the in-tree port as root.
		if grep -q '^daemon_user=.*_sysmanage' /etc/rc.d/sysmanage 2>/dev/null; then
			echo _sysmanage
		else
			echo root
		fi
		;;
	Linux)
		if [ -f /etc/alpine-release ]; then echo root; else echo sysmanage; fi
		;;
	*) echo sysmanage ;;
	esac
}

# Root's crontab, for the platforms without a cron.d the cron daemon reads.
cron_line() {
	echo "* * * * * $SELF >/dev/null 2>&1"
}

remove_cron() {
	current=$(crontab -l -u root 2>/dev/null) || current=""
	printf '%s\n' "$current" | grep -v 'sysmanage-restart-helper' \
	    | crontab -u root -
}

install_cron() {
	current=$(crontab -l -u root 2>/dev/null) || current=""
	if printf '%s\n' "$current" | grep -q 'sysmanage-restart-helper'; then
		return 0
	fi
	{ [ -n "$current" ] && printf '%s\n' "$current"; cron_line; } | crontab -u root -
}

restart_sysmanage() {
	if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
		systemctl restart sysmanage.service
	elif [ "$os" = Darwin ]; then
		launchctl kickstart -k system/com.sysmanage.server
	elif [ "$os" = OpenBSD ]; then
		rcctl restart sysmanage
	elif command -v rc-service >/dev/null 2>&1; then
		rc-service sysmanage restart
	else
		service sysmanage restart
	fi
}

refuse() {
	log "refused the restart request $request: $1"
	rm -f "$request" || log "could not remove $request"
	exit 1
}

case "${1:-}" in
--install-cron) install_cron; exit $? ;;
--remove-cron) remove_cron; exit $? ;;
esac

request=${1:-$(default_request)}
owner=${2:-$(default_owner)}

# Nothing asked for: the common case for the cron watchers.
if [ ! -e "$request" ] && [ ! -L "$request" ]; then
	exit 0
fi

[ -L "$request" ] && refuse "it is a symlink"
# find does not follow symlinks; -prune keeps it to this one path.
[ -n "$(find "$request" -prune -type f 2>/dev/null)" ] \
    || refuse "it is not a regular file"
[ -n "$(find "$request" -prune -type f -user "$owner" 2>/dev/null)" ] \
    || refuse "it is not owned by $owner"
[ -z "$(find "$request" -prune -mmin +"$MAX_AGE_MINUTES" 2>/dev/null)" ] \
    || refuse "it is older than $MAX_AGE_MINUTES minutes"

# Remove the request before restarting: a watcher that fires again finds
# nothing, and a failed removal never turns into a restart loop.
if ! rm -f "$request" || [ -e "$request" ]; then
	log "could not remove $request; not restarting"
	exit 1
fi

log "restarting sysmanage (requested from the SysManage UI)"
restart_sysmanage
status=$?
if [ "$status" -eq 0 ]; then
	log "sysmanage restarted"
else
	log "restarting sysmanage failed (exit $status)"
fi
exit "$status"
