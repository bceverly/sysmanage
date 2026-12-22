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
# Every run also writes the SHA-256 of OpenBAO's init.json (never its
# content) for the server's unseal escrow warning; see
# write_openbao_fingerprint below.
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

# --- Agent mutual TLS on a fresh install (28.4, Bryan 2026-12-18) ----------
#
# nginx can ask agents for their client certificates only once the SysManage
# CA exists, and the server creates the CA at its first start -- after the
# package's post-install has run.  So the server writes "nginx-mtls-request"
# beside the restart request once its CA exists and the snippet does not; the
# path watcher (systemd, launchd) runs this helper for it, and the cron
# watchers run it every minute anyway.  Every run then writes the snippet
# when the CA exists and the snippet does not, keeps it only if nginx accepts
# it (otherwise nginx is left as it was: without the snippet), and reloads
# nginx.  An existing snippet is never touched.  Nothing
# in the request is read; it is only removed.

# Sets mtls_snippet, mtls_ca, nginx_test and nginx_reload for this platform;
# returns 1 where this helper has no nginx to manage.
mtls_platform() {
	mtls_ca=/etc/sysmanage/certs/ca.crt
	mtls_snippet=/etc/sysmanage/nginx/agent-mtls.conf
	sm_bin=/usr/lib/sysmanage-nginx/sbin/nginx
	sm_conf=/etc/sysmanage-nginx/nginx.conf
	nginx_reload="systemctl reload nginx"
	sm_reload="systemctl reload sysmanage-nginx"
	case "$os" in
	FreeBSD)
		mtls_snippet=/usr/local/etc/sysmanage/nginx/agent-mtls.conf
		sm_bin=/usr/local/lib/sysmanage-nginx/sbin/nginx
		sm_conf=/usr/local/etc/sysmanage-nginx/nginx.conf
		nginx_reload="service nginx reload"
		sm_reload="service sysmanage_nginx reload"
		;;
	NetBSD)
		mtls_snippet=/usr/pkg/etc/sysmanage/nginx/agent-mtls.conf
		sm_bin=/usr/pkg/lib/sysmanage-nginx/sbin/nginx
		sm_conf=/usr/pkg/etc/sysmanage-nginx/nginx.conf
		nginx_reload="/etc/rc.d/nginx reload"
		sm_reload="/etc/rc.d/sysmanage_nginx reload"
		;;
	OpenBSD)
		sm_bin=/usr/local/lib/sysmanage-nginx/sbin/nginx
		nginx_reload="rcctl reload nginx"
		sm_reload="rcctl reload sysmanage_nginx"
		;;
	Darwin)
		mtls_snippet=/usr/local/etc/sysmanage/nginx/agent-mtls.conf
		sm_bin=/nonexistent
		nginx_reload="nginx -s reload"
		;;
	Linux)
		if [ -f /etc/alpine-release ]; then
			nginx_reload="rc-service nginx reload"
			sm_reload="rc-service sysmanage-nginx reload"
		fi
		;;
	esac
	if [ -x "$sm_bin" ]; then
		nginx_test="$sm_bin -c $sm_conf -t"
		nginx_reload=$sm_reload
	elif command -v nginx >/dev/null 2>&1; then
		nginx_test="nginx -t"
	else
		return 1
	fi
	return 0
}

ensure_agent_mtls() {
	mtls_request="$(dirname "$request")/nginx-mtls-request"
	if [ -e "$mtls_request" ] || [ -L "$mtls_request" ]; then
		rm -f "$mtls_request" || log "could not remove $mtls_request"
	fi
	mtls_platform || return 0
	[ -f "$mtls_ca" ] && [ ! -L "$mtls_ca" ] || return 0
	[ -e "$mtls_snippet" ] && return 0
	mkdir -p "$(dirname "$mtls_snippet")" || return 0
	printf '%s\n' '# Written by SysManage once its CA existed: agent mutual TLS.' \
	    'ssl_verify_client optional_no_ca;' \
	    "ssl_client_certificate $mtls_ca;" > "$mtls_snippet.new" || return 0
	chmod 0644 "$mtls_snippet.new"
	mv -f "$mtls_snippet.new" "$mtls_snippet"
	if $nginx_test >/dev/null 2>&1; then
		if $nginx_reload >/dev/null 2>&1; then
			log "nginx now asks agents for their client certificates"
		else
			log "wrote $mtls_snippet; reloading nginx failed, it applies at the next nginx start"
		fi
		return 0
	fi
	# Taken out only when IT is what nginx rejects (a server with no TLS
	# certificate yet fails the test either way).
	mv -f "$mtls_snippet" "$mtls_snippet.try"
	if $nginx_test >/dev/null 2>&1; then
		rm -f "$mtls_snippet.try"
		log "nginx refused the agent certificate settings; left them out ($mtls_ca)"
	else
		mv -f "$mtls_snippet.try" "$mtls_snippet"
		log "wrote $mtls_snippet; nginx fails its test for another reason, not reloaded"
	fi
	return 0
}

# --- OpenBAO unseal material escrow (28.5, Bryan 2026-12-22) ----------------
#
# OpenBAO's init.json (unseal key and root token) is root-only and left out
# of the server's own backup, so the operator keeps a copy.  The server warns
# while the copy it was told about is not the current one, but it never
# reads the file: every run of this helper writes the file's SHA-256 -- the
# hash only -- to openbao-unseal.sha256 beside the restart request (mode
# 0644).  The server asks for a fresh one with openbao-fingerprint-request
# (path watchers); nothing in that request is read, it is only removed.  No
# init.json (a source install, or OpenBAO elsewhere): no fingerprint file.

openbao_keyfile() {
	case "$os" in
	FreeBSD)
		kf=$(sysrc -n sysmanage_openbao_keyfile 2>/dev/null)
		echo "${kf:-/var/lib/openbao/init.json}"
		;;
	*) echo /var/lib/openbao/init.json ;;
	esac
}

sha256_of() {
	if command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$1" | awk '{print $1}'
	elif command -v sha256 >/dev/null 2>&1; then
		sha256 -q "$1"
	elif command -v shasum >/dev/null 2>&1; then
		shasum -a 256 "$1" | awk '{print $1}'
	else
		openssl dgst -sha256 -r "$1" | awk '{print $1}'
	fi
}

write_openbao_fingerprint() {
	state_dir=$(dirname "$request")
	fp_request="$state_dir/openbao-fingerprint-request"
	fp_file="$state_dir/openbao-unseal.sha256"
	if [ -e "$fp_request" ] || [ -L "$fp_request" ]; then
		rm -f "$fp_request" || log "could not remove $fp_request"
	fi
	[ -d "$state_dir" ] && [ ! -L "$state_dir" ] || return 0
	keyfile=$(openbao_keyfile)
	if [ -L "$keyfile" ] || [ ! -f "$keyfile" ]; then
		rm -f "$fp_file"
		return 0
	fi
	digest=$(sha256_of "$keyfile" 2>/dev/null | tr 'A-F' 'a-f')
	case "$digest" in
	*[!0-9a-f]* | "") rm -f "$fp_file"; return 0 ;;
	esac
	[ "${#digest}" -eq 64 ] || { rm -f "$fp_file"; return 0; }
	# The state directory belongs to the server's account: a fresh name made
	# by mktemp (never a fixed one it could have planted a link at), then a
	# rename, which replaces a link instead of writing through it.
	tmp=$(mktemp "$state_dir/.openbao-fp.XXXXXX") || return 0
	if printf '%s\n' "$digest" > "$tmp" && chmod 0644 "$tmp" \
	    && mv -f "$tmp" "$fp_file"; then
		return 0
	fi
	rm -f "$tmp"
	return 0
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

ensure_agent_mtls
write_openbao_fingerprint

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
