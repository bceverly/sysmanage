#!/bin/sh
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Package a build-nginx.sh tree built on macOS as sysmanage-nginx for an
# air-gapped Mac (ROADMAP 28.35, 2026-12-27): a Mac with no Homebrew has no
# nginx at all, and the SysManage server serves its console only through
# nginx.  The release attaches it; the server's air-gap media carry it
# (scripts/buildAirGapBundle.sh) and their macos/install.sh unpacks it before
# the server's .pkg, whose postinstall then serves SysManage's site with it.
#
#   package-macos.sh TREE.tar.gz VERSION ARCH OUTDIR
#
# Writes OUTDIR/sysmanage-nginx-VERSION-macos-ARCH.tar.gz (ARCH arm64 or
# x86_64), an archive rooted at / of /usr/local/lib/sysmanage-nginx: the
# tree, plus in libexec/ the configuration sample (workers as _www, including
# the site the server's postinstall writes to
# /usr/local/etc/nginx/servers/sysmanage-nginx.conf), the launchd job
# (com.sysmanage.nginx) and enable-macos.sh, which puts both in place.

set -eu

[ $# -eq 4 ] || { echo "usage: $0 TREE.tar.gz VERSION ARCH OUTDIR" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
FILES=$HERE/files
TREE=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
VERSION=$2
ARCH=$3
[ -n "$VERSION" ] || { echo "package-macos.sh: VERSION is empty" >&2; exit 2; }
case "$ARCH" in arm64 | x86_64) ;; *) echo "package-macos.sh: ARCH must be arm64 or x86_64" >&2; exit 2 ;; esac
mkdir -p "$4"
OUTDIR=$(cd "$4" && pwd)

PREFIX=/usr/local/lib/sysmanage-nginx
ETC=/usr/local/etc/sysmanage-nginx
SITE=/usr/local/etc/nginx/servers/sysmanage-nginx.conf
STATE=/var/db/sysmanage-nginx
LOGS=/var/log/sysmanage-nginx
PLIST_NAME=com.sysmanage.nginx.plist

WORK=$(mktemp -d "${TMPDIR:-/tmp}/sm-nginx-macos.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
ROOT=$WORK/root
mkdir -p "$ROOT"
tar -xzf "$TREE" -C "$ROOT"
[ -x "$ROOT$PREFIX/sbin/nginx" ] || { echo "$TREE holds no $PREFIX/sbin/nginx" >&2; exit 1; }
LIBEXEC=$ROOT$PREFIX/libexec
mkdir -p "$LIBEXEC"

sed -e "s|@USER@|_www|" -e "s|@PREFIX@|$PREFIX|" -e "s|@SITE@|$SITE|" \
	"$FILES/nginx.conf.in" > "$LIBEXEC/nginx.conf.sample"

cat > "$LIBEXEC/$PLIST_NAME" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>Label</key><string>com.sysmanage.nginx</string>
	<key>ProgramArguments</key>
	<array>
		<string>$PREFIX/sbin/nginx</string>
		<string>-c</string>
		<string>$ETC/nginx.conf</string>
		<string>-g</string>
		<string>daemon off;</string>
	</array>
	<key>RunAtLoad</key><true/>
	<key>KeepAlive</key><true/>
	<key>ThrottleInterval</key><integer>30</integer>
	<key>StandardErrorPath</key><string>$LOGS/launchd.log</string>
</dict>
</plist>
EOF

# Run as root by the server's postinstall once the site is in place, and by
# hand after a reinstall.  An edited nginx.conf survives (only a missing one
# is made from the sample).
cat > "$LIBEXEC/enable-macos.sh" <<EOF
#!/bin/sh
# sysmanage-nginx on macOS: configuration, directories and the launchd job.
set -eu
mkdir -p $ETC $STATE $LOGS "\$(dirname $SITE)"
chmod 0750 $LOGS
[ -f $ETC/nginx.conf ] || cp $PREFIX/libexec/nginx.conf.sample $ETC/nginx.conf
cp $PREFIX/libexec/$PLIST_NAME /Library/LaunchDaemons/$PLIST_NAME
chown root:wheel /Library/LaunchDaemons/$PLIST_NAME
chmod 0644 /Library/LaunchDaemons/$PLIST_NAME
if ! $PREFIX/sbin/nginx -t -q -c $ETC/nginx.conf; then
	echo "sysmanage-nginx: the configuration does not pass nginx -t yet (TLS certificate?); launchd retries it." >&2
fi
launchctl bootout system/com.sysmanage.nginx 2>/dev/null || true
launchctl bootstrap system /Library/LaunchDaemons/$PLIST_NAME 2>/dev/null \\
	|| launchctl load -w /Library/LaunchDaemons/$PLIST_NAME
echo "sysmanage-nginx: serving SysManage from launchd (com.sysmanage.nginx)."
EOF
chmod 0755 "$LIBEXEC/enable-macos.sh"

OUT=$OUTDIR/sysmanage-nginx-$VERSION-macos-$ARCH.tar.gz
# Owned by root:wheel on the Mac however the build ran.
(cd "$ROOT" && tar -czf "$OUT" --uid 0 --gid 0 ."$PREFIX" 2>/dev/null) \
	|| (cd "$ROOT" && tar -czf "$OUT" --owner=0 --group=0 ."$PREFIX")
echo "package-macos.sh: wrote $OUT"
