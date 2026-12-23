#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Package a build-nginx.sh tree (Linux) as the sysmanage-nginx deb or rpm
# (ROADMAP 28.18, decided 2026-12-09: a separate, per-processor package that
# takes ports 80 and 443 from the system nginx).
#
#   package-linux.sh deb|rpm TREE.tar.gz VERSION OUTDIR
#
# VERSION is the SysManage release it ships with.  The processor comes from
# the tree's own record (SYSMANAGE-NGINX).  Needs dpkg-deb for a deb and
# rpmbuild for an rpm; neither runs anything from the tree, so a runner of
# one processor packages them all.  One deb serves Debian and Ubuntu, one rpm
# the Red Hat family and SUSE: the binary links nothing but the C library,
# built against the oldest one served.

set -eu

[ $# -eq 4 ] || { echo "usage: $0 deb|rpm TREE.tar.gz VERSION OUTDIR" >&2; exit 2; }
FORMAT=$1
TREE=$2
VERSION=$3
OUTDIR=$4
HERE=$(cd "$(dirname "$0")" && pwd)
FILES=$HERE/files
PREFIX=/usr/lib/sysmanage-nginx

WORK=$(mktemp -d "${TMPDIR:-/tmp}/sm-nginx-pkg.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
ROOT=$WORK/root
mkdir -p "$ROOT" "$OUTDIR"
OUTDIR=$(cd "$OUTDIR" && pwd)
tar -xzf "$TREE" -C "$ROOT"
[ -x "$ROOT$PREFIX/sbin/nginx" ] || { echo "$TREE holds no $PREFIX/sbin/nginx" >&2; exit 1; }
MACHINE=$(sed -n 's/^os Linux [^ ]* //p' "$ROOT$PREFIX/SYSMANAGE-NGINX")

case "$FORMAT" in
	deb)
		USER=www-data
		SITE=/etc/nginx/sites-available/sysmanage-nginx.conf
		UNIT_DIR=/lib/systemd/system
		case "$MACHINE" in
			x86_64) ARCH=amd64 ;;
			aarch64) ARCH=arm64 ;;
			riscv64) ARCH=riscv64 ;;
			ppc64le) ARCH=ppc64el ;;
			s390x) ARCH=s390x ;;
			*) echo "no deb architecture for $MACHINE" >&2; exit 1 ;;
		esac ;;
	rpm)
		USER=nginx
		SITE=/etc/nginx/conf.d/sysmanage-nginx.conf
		UNIT_DIR=/usr/lib/systemd/system
		ARCH=$MACHINE ;;
	*) echo "format must be deb or rpm" >&2; exit 2 ;;
esac

# The tree's files plus the package's own.
install -d "$ROOT/etc/sysmanage-nginx" "$ROOT/etc/logrotate.d" "$ROOT$UNIT_DIR" \
	"$ROOT$PREFIX/libexec" "$ROOT/var/log/sysmanage-nginx" "$ROOT/var/lib/sysmanage-nginx"
sed -e "s|@USER@|$USER|" -e "s|@PREFIX@|$PREFIX|" -e "s|@SITE@|$SITE|" \
	"$FILES/nginx.conf.in" > "$ROOT/etc/sysmanage-nginx/nginx.conf"
install -m 0644 "$FILES/sysmanage-nginx.service" "$ROOT$UNIT_DIR/sysmanage-nginx.service"
install -m 0644 "$FILES/sysmanage-nginx.logrotate" "$ROOT/etc/logrotate.d/sysmanage-nginx"
install -m 0755 "$FILES/takeover.sh" "$ROOT$PREFIX/libexec/takeover.sh"
chmod 0750 "$ROOT/var/log/sysmanage-nginx"

DESC_SHORT="nginx with OpenSSL 3.5 for SysManage (post-quantum key exchange)"
DESC_LONG="SysManage's own nginx, for systems whose nginx links an OpenSSL too old
to offer post-quantum key exchange (X25519MLKEM768).  OpenSSL $(sed -n 's/^openssl \([^ ]*\).*/\1/p' "$ROOT$PREFIX/SYSMANAGE-NGINX"),
PCRE2 and zlib are linked in.  It serves the SysManage site the server
package installs and takes ports 80 and 443 from the system nginx when that
serves nothing else; removing it gives them back."

case "$FORMAT" in
deb)
	mkdir -p "$ROOT/DEBIAN"
	SIZE=$(du -sk "$ROOT" | cut -f1)
	{
		echo "Package: sysmanage-nginx"
		echo "Version: $VERSION"
		echo "Architecture: $ARCH"
		echo "Maintainer: Bryan Everly <bryan@theeverlys.com>"
		echo "Installed-Size: $SIZE"
		echo "Depends: libc6"
		echo "Section: httpd"
		echo "Priority: optional"
		echo "Homepage: https://sysmanage.org"
		echo "Description: $DESC_SHORT"
		echo "$DESC_LONG" | sed -e 's/^$/./' -e 's/^/ /'
	} > "$ROOT/DEBIAN/control"
	printf '%s\n' /etc/sysmanage-nginx/nginx.conf /etc/logrotate.d/sysmanage-nginx \
		> "$ROOT/DEBIAN/conffiles"
	cat > "$ROOT/DEBIAN/postinst" <<EOF
#!/bin/sh
set -e
if [ "\$1" = configure ]; then
	systemctl daemon-reload >/dev/null 2>&1 || true
	$PREFIX/libexec/takeover.sh start || true
fi
EOF
	cat > "$ROOT/DEBIAN/prerm" <<EOF
#!/bin/sh
set -e
if [ "\$1" = remove ]; then
	$PREFIX/libexec/takeover.sh stop || true
fi
EOF
	cat > "$ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = purge ]; then
	rm -rf /var/log/sysmanage-nginx /var/lib/sysmanage-nginx
fi
systemctl daemon-reload >/dev/null 2>&1 || true
EOF
	chmod 0755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/prerm" "$ROOT/DEBIAN/postrm"
	OUT=$OUTDIR/sysmanage-nginx_${VERSION}_${ARCH}.deb
	dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT" >/dev/null ;;
rpm)
	mkdir -p "$WORK/rpm/SPECS" "$WORK/rpm/RPMS"
	SPEC=$WORK/rpm/SPECS/sysmanage-nginx.spec
	{
		echo "Name: sysmanage-nginx"
		echo "Version: $VERSION"
		echo "Release: 1"
		echo "Summary: $DESC_SHORT"
		echo "License: BSD-2-Clause AND Apache-2.0 AND BSD-3-Clause AND Zlib"
		echo "URL: https://sysmanage.org"
		# Built elsewhere and already checked: take the files as they are.
		echo "AutoReqProv: no"
		echo "Requires: systemd"
		echo "%define debug_package %{nil}"
		echo "%define __strip /bin/true"
		echo "%define __os_install_post %{nil}"
		echo "%description"
		echo "$DESC_LONG"
		echo "%install"
		echo "cp -a $ROOT/. %{buildroot}/"
		echo "%post"
		echo "systemctl daemon-reload >/dev/null 2>&1 || :"
		echo "$PREFIX/libexec/takeover.sh start || :"
		echo "%preun"
		echo "if [ \$1 -eq 0 ]; then $PREFIX/libexec/takeover.sh stop || :; fi"
		echo "%postun"
		echo "systemctl daemon-reload >/dev/null 2>&1 || :"
		echo "%files"
		echo "$PREFIX"
		echo "%dir /etc/sysmanage-nginx"
		echo "%config(noreplace) /etc/sysmanage-nginx/nginx.conf"
		echo "%config(noreplace) /etc/logrotate.d/sysmanage-nginx"
		echo "$UNIT_DIR/sysmanage-nginx.service"
		echo "%dir %attr(0750,root,root) /var/log/sysmanage-nginx"
		echo "%dir /var/lib/sysmanage-nginx"
	} > "$SPEC"
	# _rpmformat 4: rpm 6 (Ubuntu 26.04) builds the v6 format by default;
	# EL and SUSE run rpm 4, which reads v4.  rpm 4 ignores the define.
	rpmbuild --quiet -bb --target "$ARCH" --define "_topdir $WORK/rpm" \
		--define "_rpmformat 4" --define "_build_id_links none" "$SPEC"
	find "$WORK/rpm/RPMS" -name '*.rpm' -exec cp {} "$OUTDIR/" \;
	OUT=$(find "$OUTDIR" -name "sysmanage-nginx-$VERSION-1.$ARCH.rpm")
	# The lead's major version byte: 3 is the v4 package format, 4 is v6.
	[ "$(od -An -tu1 -j4 -N1 "$OUT" | tr -d ' ')" = 3 ] ||
		{ echo "$OUT is not in the v4 package format" >&2; exit 1; } ;;
esac
echo "$OUT"
