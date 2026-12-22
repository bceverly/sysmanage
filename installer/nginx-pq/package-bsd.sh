#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Package a build-nginx.sh tree as sysmanage-nginx for FreeBSD (.pkg, with
# `pkg create`), NetBSD or OpenBSD (.tgz, with each one's `pkg_create`).  Runs on the BSD the
# tree was built on, as root, after build-nginx.sh (CI's VM, or a lab VM).
#
#   package-bsd.sh TREE.tar.gz VERSION OUTDIR
#
# A cross-built tree (build-nginx-cross.sh) is packed on Linux instead:
# installer/cross/package-cross.sh runs this with NGINX_PKG_OS (FreeBSD or
# NetBSD) and NGINX_PKG_STAGE_ONLY=1, and it then writes to OUTDIR what it
# would hand pkg create / pkg_create (root/, the scripts, comment, desc)
# instead of making the package, so both packages hold the same files and
# scripts.
#
# The package installs the tree, its nginx.conf (a configuration file),
# the rc script, and takeover.sh; installing it hands ports 80 and 443 to
# it when the system nginx serves only SysManage, removing it gives them
# back (ROADMAP 28.18, decided 2026-12-09).

set -eu

[ $# -eq 3 ] || { echo "usage: $0 TREE.tar.gz VERSION OUTDIR" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
FILES=$HERE/files
TREE=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
VERSION=$2
# An empty version makes sysmanage-nginx-.pkg and the job looks for a file
# that was never made (v3.16.0.0, where the VM never got VERSION).
[ -n "$VERSION" ] || { echo "package-bsd.sh: VERSION is empty" >&2; exit 2; }
mkdir -p "$3"
OUTDIR=$(cd "$3" && pwd)
PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/pkg/sbin:/usr/pkg/bin

OS=${NGINX_PKG_OS:-$(uname -s)}
case "$OS" in
	FreeBSD)
		LOCAL=/usr/local
		USER=www
		SITE=/usr/local/etc/nginx/sysmanage-nginx.conf
		ETC=/usr/local/etc/sysmanage-nginx
		RCDIR=/usr/local/etc/rc.d
		RCVAR=sysmanage_nginx_enable
		# Written into the rc script as it stands.
		# shellcheck disable=SC2016
		DEFAULT=': ${sysmanage_nginx_enable:="NO"}'
		REQUIRE=cleanvar ;;
	NetBSD)
		LOCAL=/usr/pkg
		USER=nginx
		SITE=/usr/pkg/etc/nginx/conf.d/sysmanage-nginx.conf
		ETC=/usr/pkg/etc/sysmanage-nginx
		# pkgsrc keeps rc scripts with the package; +INSTALL copies it to
		# /etc/rc.d, where NetBSD's rc looks.
		RCDIR=/usr/pkg/share/examples/rc.d
		RCVAR=sysmanage_nginx
		DEFAULT=''
		REQUIRE=DAEMON ;;
	OpenBSD)
		LOCAL=/usr/local
		USER=www
		# The server package's site file (installer/openbsd).
		SITE=/etc/nginx/conf.d/sysmanage-nginx.conf
		ETC=/etc/sysmanage-nginx
		RCDIR=/etc/rc.d ;;
	*) echo "package-bsd.sh: $OS is not a target" >&2; exit 2 ;;
esac
PREFIX=$LOCAL/lib/sysmanage-nginx
STATE=/var/db/sysmanage-nginx

WORK=$(mktemp -d "${TMPDIR:-/tmp}/sm-nginx-pkg.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
ROOT=$WORK/root
mkdir -p "$ROOT"
tar -xzf "$TREE" -C "$ROOT"
[ -x "$ROOT$PREFIX/sbin/nginx" ] || { echo "$TREE holds no $PREFIX/sbin/nginx" >&2; exit 1; }
mkdir -p "$ROOT$ETC" "$ROOT$RCDIR" "$ROOT$PREFIX/libexec" "$ROOT$STATE" "$ROOT/var/log/sysmanage-nginx"
# OpenBSD keeps a package's sample under share/examples; @sample copies it
# to /etc unless one is there.
SAMPLE=$ROOT$ETC/nginx.conf.sample
if [ "$OS" = OpenBSD ]; then
	SAMPLE=$ROOT$LOCAL/share/examples/sysmanage-nginx/nginx.conf
	mkdir -p "$(dirname "$SAMPLE")"
	rmdir "$ROOT$ETC"
fi
sed -e "s|@USER@|$USER|" -e "s|@PREFIX@|$PREFIX|" -e "s|@SITE@|$SITE|" \
	"$FILES/nginx.conf.in" > "$SAMPLE"
if [ "$OS" = OpenBSD ]; then
	sed -e "s|@PREFIX@|$PREFIX|g" -e "s|@CONF@|$ETC/nginx.conf|" -e "s|@STATE@|$STATE|g" \
		"$FILES/sysmanage_nginx.openbsd.rc.in" > "$ROOT$RCDIR/sysmanage_nginx"
else
	sed -e "s|@PREFIX@|$PREFIX|g" -e "s|@CONF@|$ETC/nginx.conf|" -e "s|@STATE@|$STATE|g" \
		-e "s|@RCVAR@|$RCVAR|" -e "s|@DEFAULT@|$DEFAULT|" -e "s|@REQUIRE@|$REQUIRE|" \
		"$FILES/sysmanage_nginx.rc.in" > "$ROOT$RCDIR/sysmanage_nginx"
fi
chmod 0755 "$ROOT$RCDIR/sysmanage_nginx"
install -m 0755 "$FILES/takeover.sh" "$ROOT$PREFIX/libexec/takeover.sh"
OSSL=$(sed -n 's/^openssl \([^ ]*\).*/\1/p' "$ROOT$PREFIX/SYSMANAGE-NGINX")
COMMENT="nginx with OpenSSL 3.5 for SysManage (post-quantum key exchange)"
DESC="SysManage's own nginx, for systems whose nginx links an OpenSSL too old
to offer post-quantum key exchange (X25519MLKEM768).  OpenSSL $OSSL, PCRE2
and zlib are linked in.  It serves the SysManage site the server package
installs and takes ports 80 and 443 from the system nginx when that serves
nothing else; removing it gives them back."

# Every file, relative to LOCAL (the package prefix).
( cd "$ROOT$LOCAL" && find . -type f | sed 's|^\./||' | sort ) > "$WORK/files"

# Install: the configuration from its sample unless one is there (an edit
# survives upgrades), the directories, then the ports.
POST_INSTALL="mkdir -p $STATE /var/log/sysmanage-nginx
chmod 0750 /var/log/sysmanage-nginx
[ -f $ETC/nginx.conf ] || cp $ETC/nginx.conf.sample $ETC/nginx.conf
SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh start || true"
PRE_DEINSTALL="SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh stop || true"

# NetBSD's package scripts: pkg_add passes the package name and the stage
# (PRE-INSTALL, POST-INSTALL, DEINSTALL...) as arguments.  The workers run
# as nginx, the account pkgsrc's nginx creates; where that is not installed
# (NetBSD riscv64 from the air-gap media) the package creates it, as
# pkgsrc would.
cat > "$WORK/install" <<EOI
#!/bin/sh
case "\$2" in
PRE-INSTALL)
	if ! id $USER >/dev/null 2>&1; then
		/usr/sbin/groupinfo -e $USER || /usr/sbin/groupadd $USER
		/usr/sbin/useradd -g $USER -d /nonexistent -s /sbin/nologin -c "nginx web server" $USER
	fi ;;
POST-INSTALL)
	cp $RCDIR/sysmanage_nginx /etc/rc.d/sysmanage_nginx
	chmod 0555 /etc/rc.d/sysmanage_nginx
$POST_INSTALL ;;
esac
exit 0
EOI
cat > "$WORK/deinstall" <<EOI
#!/bin/sh
case "\$2" in
DEINSTALL)
	$PRE_DEINSTALL
	rm -f /etc/rc.d/sysmanage_nginx ;;
esac
exit 0
EOI

if [ "${NGINX_PKG_STAGE_ONLY:-0}" = 1 ]; then
	cp -Rp "$ROOT" "$OUTDIR/root"
	printf '#!/bin/sh\n%s\n' "$POST_INSTALL" > "$OUTDIR/post-install"
	printf '#!/bin/sh\n%s\n' "$PRE_DEINSTALL" > "$OUTDIR/pre-deinstall"
	cp "$WORK/install" "$OUTDIR/install"
	cp "$WORK/deinstall" "$OUTDIR/deinstall"
	echo "$COMMENT" > "$OUTDIR/comment"
	echo "$DESC" > "$OUTDIR/desc"
	printf '%s\n' "$STATE" /var/log/sysmanage-nginx > "$OUTDIR/dirs"
	exit 0
fi

case "$OS" in
FreeBSD)
	{
		echo "name: sysmanage-nginx"
		echo "version: \"$VERSION\""
		echo "origin: sysutils/sysmanage-nginx"
		echo "comment: \"$COMMENT\""
		echo "maintainer: bryan@theeverlys.com"
		echo "www: https://sysmanage.org"
		echo "prefix: $LOCAL"
		echo "licenselogic: and"
		echo "licenses: [BSD2CLAUSE, APACHE20, BSD3CLAUSE, ZLIB]"
		echo "categories: [sysutils, www]"
		printf 'desc: <<EOD\n%s\nEOD\n' "$DESC"
		printf 'scripts: {\n  post-install: <<EOD\n%s\nEOD\n  pre-deinstall: <<EOD\n%s\nEOD\n}\n' \
			"$POST_INSTALL" "$PRE_DEINSTALL"
	} > "$WORK/manifest"
	{
		cat "$WORK/files"
		echo "@dir $STATE"
		echo "@dir /var/log/sysmanage-nginx"
	} > "$WORK/plist"
	pkg create -M "$WORK/manifest" -p "$WORK/plist" -r "$ROOT" -o "$OUTDIR"
	OUT=$OUTDIR/sysmanage-nginx-$VERSION.pkg ;;
NetBSD)
	{
		echo "@name sysmanage-nginx-$VERSION"
		echo "@cwd $LOCAL"
		cat "$WORK/files"
	} > "$WORK/plist"
	echo "$COMMENT" > "$WORK/comment"
	echo "$DESC" > "$WORK/desc"
	{
		echo "OPSYS=NetBSD"
		echo "OS_VERSION=$(uname -r)"
		echo "MACHINE_ARCH=$(uname -p)"
		echo "PKGTOOLS_VERSION=$(pkg_add -V)"
	} > "$WORK/build-info"
	(cd "$OUTDIR" && pkg_create -p "$ROOT$LOCAL" -I "$LOCAL" -f "$WORK/plist" \
		-c "$WORK/comment" -d "$WORK/desc" -B "$WORK/build-info" \
		-i "$WORK/install" -k "$WORK/deinstall" "sysmanage-nginx-$VERSION.tgz")
	OUT=$OUTDIR/sysmanage-nginx-$VERSION.tgz ;;
OpenBSD)
	# OpenBSD runs no package scripts: @sample installs the configuration
	# and the directories, @rcscript the rc script, @exec / @unexec-delete
	# hand the ports over (the removal one first, while takeover.sh is
	# still there).  The rc script is outside LOCAL, hence its full path.
	# pkg_create sets the name, pkgpath and arch itself (-D, -A), and
	# refuses a COMMENT over 60 characters.
	{
		echo "@unexec-delete env SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh stop || true"
		# Its own directories are listed too (the shared ones, lib/ and
		# share/examples/, belong to the base system).
		( cd "$ROOT$LOCAL" && {
			find lib/sysmanage-nginx share/examples/sysmanage-nginx -type d |
				sed 's|$|/|'
			grep -v '^share/examples/sysmanage-nginx/nginx.conf$' "$WORK/files"
		} | sort )
		echo "share/examples/sysmanage-nginx/nginx.conf"
		echo "@sample $ETC/"
		echo "@sample $ETC/nginx.conf"
		echo "@rcscript $RCDIR/sysmanage_nginx"
		# The state and log directories fill up while it runs, so they are
		# made here (and again by rc_pre) rather than listed: pkg_delete
		# would fail to remove them and print an error for each.  They stay
		# after removal, like any port's logs; pkg_delete -c removes them.
		echo "@exec install -d -m 0755 $STATE"
		echo "@exec install -d -m 0750 /var/log/sysmanage-nginx"
		echo "@extraunexec rm -rf $STATE /var/log/sysmanage-nginx"
		echo "@exec env SYSMANAGE_NGINX_FROM_PKG=1 $PREFIX/libexec/takeover.sh start || true"
	} > "$WORK/plist"
	echo "$DESC" > "$WORK/desc"
	rmdir "$ROOT$STATE" "$ROOT/var/log/sysmanage-nginx" 2>/dev/null || true
	(cd "$OUTDIR" && pkg_create -A "$(uname -m)" -d "$WORK/desc" \
		-D COMMENT="nginx with OpenSSL 3.5 for SysManage (post-quantum)" \
		-D MAINTAINER="Bryan Everly <bryan@theeverlys.com>" -D FULLPKGPATH=sysutils/sysmanage-nginx \
		-f "$WORK/plist" -B "$ROOT" -p "$LOCAL" "sysmanage-nginx-$VERSION.tgz")
	OUT=$OUTDIR/sysmanage-nginx-$VERSION.tgz ;;
esac
ls -l "$OUT"
