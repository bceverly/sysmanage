#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Hand SysManage's ports (80 and 443) between the system nginx and
# sysmanage-nginx (ROADMAP 28.18, decided 2026-12-09: ours takes them).
#
#   takeover.sh start   sysmanage-nginx serves SysManage: run by its package
#                       after install and upgrade, and by the SysManage
#                       package each time it configures (so a server
#                       installed later, or a certificate added later, is
#                       picked up).  Safe to run any number of times.
#   takeover.sh stop    give the ports back: run when sysmanage-nginx is
#                       removed.  The system nginx is started again only if
#                       this script was what disabled it.
#
# It never takes the ports from a system nginx that serves other sites too:
# that nginx keeps serving everything, SysManage included (classical key
# exchange only), and it says what to do.  It never stops a working nginx
# for a configuration that fails its test.

set -u

PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/pkg/sbin:/usr/pkg/bin
OURS=sysmanage-nginx
# The site file ours includes, checked against the system nginx (OpenBSD).
SITE=
case "$(uname -s)" in
	FreeBSD)
		PREFIX=/usr/local/lib/sysmanage-nginx
		CONF=/usr/local/etc/sysmanage-nginx/nginx.conf
		STATE=/var/db/sysmanage-nginx
		OURS=sysmanage_nginx ;;
	NetBSD)
		PREFIX=/usr/pkg/lib/sysmanage-nginx
		CONF=/usr/pkg/etc/sysmanage-nginx/nginx.conf
		STATE=/var/db/sysmanage-nginx
		OURS=sysmanage_nginx ;;
	OpenBSD)
		PREFIX=/usr/local/lib/sysmanage-nginx
		SITE=/etc/nginx/conf.d/sysmanage-nginx.conf
		CONF=/etc/sysmanage-nginx/nginx.conf
		STATE=/var/db/sysmanage-nginx
		OURS=sysmanage_nginx ;;
	*)
		PREFIX=/usr/lib/sysmanage-nginx
		CONF=/etc/sysmanage-nginx/nginx.conf
		STATE=/var/lib/sysmanage-nginx ;;
esac
BIN=$PREFIX/sbin/nginx
# Present when this script disabled the system nginx, so "stop" knows to
# turn it back on.
MARK=$STATE/system-nginx-was-enabled
# FreeBSD's pkg kills every process a package script leaves running, so
# from one (SYSMANAGE_NGINX_FROM_PKG=1) nothing is started: the rc.conf
# switch is made and the one command that completes it is printed (a reboot
# completes it too).  FreeBSD 14.4 lab, 2026-12-09: a started nginx died as
# the script ended.
DEFER=0
if [ "$(uname -s)" = FreeBSD ] && [ "${SYSMANAGE_NGINX_FROM_PKG:-0}" = 1 ]; then
	DEFER=1
fi

if [ "$(uname -s)" = FreeBSD ]; then
	svc_enabled() { case "$(sysrc -n "${1}_enable" 2>/dev/null)" in [Yy][Ee][Ss]) return 0 ;; esac; return 1; }
	svc_active() { service "$1" status >/dev/null 2>&1; }
	svc_enable() { sysrc "${1}_enable=YES" >/dev/null; }
	svc_disable() { sysrc "${1}_enable=NO" >/dev/null; }
	svc_start() { service "$1" start; }
	svc_stop() { service "$1" stop >/dev/null 2>&1; }
	svc_reload() { service "$1" reload; }
	svc_known() { [ -x "/usr/local/etc/rc.d/$1" ]; }
elif [ "$(uname -s)" = NetBSD ]; then
	# rc.conf variables; the rc scripts sit in /etc/rc.d once copied there.
	svc_enabled() { grep -Eq "^$1=[\"']?[Yy][Ee][Ss]" /etc/rc.conf; }
	svc_active() { "/etc/rc.d/$1" status >/dev/null 2>&1; }
	svc_set() {
		sed "/^$1=/d" /etc/rc.conf > /etc/rc.conf.sysmanage-nginx &&
			echo "$1=$2" >> /etc/rc.conf.sysmanage-nginx &&
			cat /etc/rc.conf.sysmanage-nginx > /etc/rc.conf
		rm -f /etc/rc.conf.sysmanage-nginx
	}
	svc_enable() { svc_set "$1" YES; }
	svc_disable() { svc_set "$1" NO; }
	svc_start() { "/etc/rc.d/$1" start; }
	svc_stop() { "/etc/rc.d/$1" stop >/dev/null 2>&1; }
	svc_reload() { "/etc/rc.d/$1" reload; }
	svc_known() { [ -x "/etc/rc.d/$1" ]; }
elif [ "$(uname -s)" = OpenBSD ]; then
	svc_enabled() { rcctl ls on 2>/dev/null | grep -qx "$1"; }
	svc_active() { rcctl check "$1" >/dev/null 2>&1; }
	svc_enable() { rcctl enable "$1" >/dev/null 2>&1; }
	svc_disable() { rcctl disable "$1" >/dev/null 2>&1; }
	svc_start() { rcctl start "$1"; }
	svc_stop() { rcctl stop "$1" >/dev/null 2>&1; }
	svc_reload() { rcctl reload "$1"; }
	svc_known() { [ -x "/etc/rc.d/$1" ]; }
elif command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
	svc_enabled() { systemctl is-enabled --quiet "$1" 2>/dev/null; }
	svc_active() { systemctl is-active --quiet "$1" 2>/dev/null; }
	svc_enable() { systemctl enable "$1" >/dev/null 2>&1; }
	svc_disable() { systemctl disable "$1" >/dev/null 2>&1; }
	svc_start() { systemctl start "$1"; }
	svc_stop() { systemctl stop "$1" >/dev/null 2>&1; }
	svc_reload() { systemctl reload "$1"; }
	svc_known() { systemctl cat "$1" >/dev/null 2>&1; }
elif command -v rc-service >/dev/null 2>&1; then
	svc_enabled() { rc-update show default 2>/dev/null | grep -q "^ *$1 |"; }
	svc_active() { rc-service "$1" status >/dev/null 2>&1; }
	svc_enable() { rc-update add "$1" default >/dev/null 2>&1; }
	svc_disable() { rc-update del "$1" default >/dev/null 2>&1; }
	svc_start() { rc-service "$1" start; }
	svc_stop() { rc-service "$1" stop >/dev/null 2>&1; }
	svc_reload() { rc-service "$1" reload; }
	svc_known() { [ -x "/etc/init.d/$1" ]; }
else
	# No service manager running (a container, an image build): nothing
	# to hand over now.
	echo "sysmanage-nginx: no running service manager; start it with:"
	echo "    $BIN -c $CONF"
	exit 0
fi

# Sites the system nginx serves besides SysManage's own and the stock
# default page.  Linux: the site directories.  The BSDs have none (the
# stock nginx.conf names its sites itself), so ask that nginx for its whole
# configuration: a server block in any file but SysManage's counts, and in
# nginx.conf any beyond the one stock server.  Unreadable counts too
# ("unknown"): never take the ports from what cannot be seen.
other_sites() {
	case "$(uname -s)" in
	FreeBSD | NetBSD | OpenBSD)
		command -v nginx >/dev/null 2>&1 || return 0
		if ! dump=$(nginx -T 2>/dev/null); then
			printf ' %s' "(unknown: 'nginx -T' fails)"
			return 0
		fi
		printf '%s\n' "$dump" | awk '
			/^# configuration file / { f = $4; sub(/:$/, "", f); next }
			/^[ \t]*#/ { next }
			/(^|[ \t;{])server[ \t]*\{/ { n[f]++ }
			END {
				for (k in n) {
					if (k ~ /sysmanage-nginx\.conf$/) continue
					if (k ~ /\/nginx\.conf$/ && n[k] <= 1) continue
					printf " %s", k
				}
			}' ;;
	*)
		for f in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf /etc/nginx/http.d/*.conf; do
			[ -e "$f" ] || continue
			case "$(basename "$f")" in
				sysmanage | sysmanage-nginx.conf | default | default.conf) ;;
				*) printf ' %s' "$f" ;;
			esac
		done ;;
	esac
}

# OpenBSD's server package never installed a site file: an older server
# serves SysManage from one the administrator copied, wherever they put it.
# Taking over is safe only when the system nginx (if it serves anything)
# reads the same file ours does.
serves_our_site() {
	[ -n "$SITE" ] || return 0
	svc_enabled nginx || svc_active nginx || return 0
	nginx -T 2>/dev/null | grep -q "^# configuration file $SITE:" && return 0
	nginx -T 2>/dev/null | grep -q "^# configuration file .*sysmanage" && return 1
	return 0
}

# A FIPS-mode host keeps the system nginx and the system TLS library: ours
# carries an OpenSSL that is not a validated module, and validated modules
# have no ML-KEM yet, so FIPS and post-quantum exclude each other for now
# (ROADMAP 28.18).
fips_mode() {
	[ "$(cat /proc/sys/crypto/fips_enabled 2>/dev/null)" = 1 ]
}

# sysmanage.yaml's security.post_quantum_in_fips (Bryan 2026-12-10): the
# operator allows post-quantum on a FIPS host anyway, knowing ML-KEM is in no
# validated module yet.  Read with awk -- the block-style mapping the
# installers write; anything else counts as not set, which keeps FIPS.
fips_override() {
	_cfg="${SYSMANAGE_CONFIG:-/etc/sysmanage.yaml}"
	[ -r "$_cfg" ] || return 1
	awk '
		{ sub(/#.*/, "") }
		/^[^ \t]/ { sec = ($0 ~ /^security:[ \t]*$/) ; next }
		sec && /^[ \t]+post_quantum_in_fips:/ {
			v = $0; sub(/^[^:]*:[ \t]*/, "", v); gsub(/[ \t\047"]/, "", v)
			found = (tolower(v) == "true" || tolower(v) == "yes" || tolower(v) == "on")
		}
		END { exit found ? 0 : 1 }
	' "$_cfg"
}

do_start() {
	if fips_mode && fips_override; then
		echo "[!] WARNING: this host runs in FIPS mode, but sysmanage.yaml sets"
		echo "    security.post_quantum_in_fips, so sysmanage-nginx (OpenSSL 3.5, not"
		echo "    a validated module) takes over and offers post-quantum key exchange."
		echo "    Its connections are outside the FIPS boundary.  Remove the setting"
		echo "    and run '$0 stop' to hand the ports back to the system nginx."
	elif fips_mode; then
		if svc_active "$OURS"; then
			# FIPS switched on after the takeover: say so, change nothing.
			echo "[!] This host now runs in FIPS mode, but sysmanage-nginx (not a"
			echo "    validated module) serves SysManage.  To hand the ports back"
			echo "    to the system nginx:"
			echo "        $0 stop"
			return 0
		fi
		echo "[!] sysmanage-nginx left stopped: this host runs in FIPS mode."
		echo "    The system nginx keeps serving SysManage with its validated TLS"
		echo "    library, so connections stay classical (no post-quantum key"
		echo "    exchange) until validated modules include ML-KEM.  To use it"
		echo "    anyway (outside the FIPS boundary), set"
		echo "    security.post_quantum_in_fips: true in sysmanage.yaml, then run:"
		echo "        $0 start"
		return 0
	fi
	if ! serves_our_site && ! svc_active "$OURS"; then
		echo "[!] sysmanage-nginx left stopped: the system nginx serves SysManage from"
		echo "    a file other than $SITE.  That file is what"
		echo "    sysmanage-nginx serves, so taking over would drop your changes."
		echo "    Copy your changes into it, point the system nginx's include at it"
		echo "    (or remove that include), then run:"
		echo "        $0 start"
		return 0
	fi
	others=$(other_sites)
	if [ -n "$others" ] && ! svc_active "$OURS"; then
		echo "[!] sysmanage-nginx left stopped: the system nginx also serves"
		for f in $others; do echo "        $f"; done
		echo "    It keeps serving them and SysManage, with classical key exchange only."
		echo "    For post-quantum, serve those sites elsewhere (or add them to"
		echo "    $CONF), then run:"
		echo "        $0 start"
		return 0
	fi
	if ! "$BIN" -t -q -c "$CONF" >/dev/null 2>&1; then
		echo "[!] sysmanage-nginx not started yet: its configuration test fails:"
		"$BIN" -t -c "$CONF" 2>&1 | sed 's/^/      /'
		echo "    (A new server has no TLS certificate until one is installed.)"
		echo "    The system nginx was left as it was.  Once fixed, run:"
		echo "        $0 start"
		return 0
	fi
	if svc_active "$OURS"; then
		svc_reload "$OURS" >/dev/null 2>&1 || true
		return 0
	fi
	if [ "$DEFER" = 1 ]; then
		if svc_enabled nginx; then
			mkdir -p "$STATE"
			: > "$MARK"
			svc_disable nginx
		fi
		svc_enable "$OURS"
		echo "[OK] sysmanage-nginx will serve SysManage on ports 80 and 443 (post-quantum"
		echo "     key exchange) from the next boot.  To switch now:"
		echo "         service nginx onestop; service $OURS start"
		return 0
	fi
	if svc_known nginx && { svc_enabled nginx || svc_active nginx; }; then
		if svc_enabled nginx; then
			mkdir -p "$STATE"
			: > "$MARK"
		fi
		svc_stop nginx
		svc_disable nginx
		echo "[OK] Stopped and disabled the system nginx (it served only SysManage)."
	fi
	svc_enable "$OURS"
	if svc_start "$OURS" >/dev/null 2>&1; then
		echo "[OK] sysmanage-nginx serves SysManage on ports 80 and 443 (post-quantum key exchange)."
		return 0
	fi
	echo "[!] sysmanage-nginx failed to start; giving the ports back to the system nginx."
	svc_disable "$OURS"
	if [ -f "$MARK" ]; then
		svc_enable nginx
		svc_start nginx >/dev/null 2>&1 || true
		rm -f "$MARK"
	fi
	return 0
}

# Not stop(): OpenBSD's ksh has a built-in alias `stop` (kill -STOP), which
# turned `stop() {` into a syntax error (lab, OpenBSD 8.0, 2026-12-10).
do_stop() {
	if [ "$DEFER" = 1 ]; then
		# Left running (its files go, the process keeps serving) so the
		# site does not go dark before the system nginx is started.
		svc_disable "$OURS"
		if [ -f "$MARK" ]; then
			rm -f "$MARK"
			svc_enable nginx
		fi
		echo "[!] sysmanage-nginx is removed but still serving until you run:"
		echo "        kill -QUIT \$(cat $STATE/nginx.pid); service nginx start"
		return 0
	fi
	svc_stop "$OURS"
	svc_disable "$OURS"
	if [ -f "$MARK" ]; then
		rm -f "$MARK"
		if svc_known nginx; then
			svc_enable nginx
			if svc_start nginx >/dev/null 2>&1; then
				echo "[OK] The system nginx serves SysManage again."
			else
				echo "[!] The system nginx was re-enabled but did not start: check 'nginx -t'."
			fi
		fi
	fi
	return 0
}

case "${1:-}" in
	start) do_start ;;
	stop) do_stop ;;
	*) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
