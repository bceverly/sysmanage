#!/bin/sh
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Lay out what the release already built for container/Dockerfile's named
# build contexts (ROADMAP 28.38, "The container image uses what the release
# already built"), so the image build compiles neither nginx nor the web
# console again:
#
#   release-inputs.sh DEB_DIR DIST_DIR OUT
#
#   DEB_DIR   the release's sysmanage-nginx packages: one sysmanage-nginx_*.deb
#             per processor the image is built for (amd64, arm64), from the
#             build-sysmanage-nginx artifacts
#   DIST_DIR  the release's web console (build-frontend's frontend/dist)
#   OUT       made here: OUT/nginx-trees/<amd64|arm64>/usr/lib/sysmanage-nginx
#             and OUT/frontend-dist
#
# then
#
#   docker buildx build -f container/Dockerfile --target nginx \
#     --build-arg NGINX_TREE=nginx-release --build-context nginx-trees=OUT/nginx-trees \
#     --build-arg FRONTEND=frontend-release --build-context frontend-dist=OUT/frontend-dist .
#
# The tree is the one each .deb installs, less the package's own libexec/
# (takeover.sh, for a host's system nginx; the image has none), which is
# exactly the build-nginx.sh tree the release built and checked (static,
# only the C library, a live X25519MLKEM768 handshake).  Each tree must say,
# in its own build record, that it is for the processor it is filed under,
# so an amd64 binary can never land in the arm64 image.  Needs dpkg-deb.

set -eu

[ $# -eq 3 ] || { echo "usage: $0 DEB_DIR DIST_DIR OUT" >&2; exit 2; }
DEB_DIR=$1
DIST_DIR=$2
OUT=$3
PREFIX=usr/lib/sysmanage-nginx
ARCHES=${RELEASE_INPUT_ARCHES:-amd64 arm64}

fail() { echo "release-inputs.sh: $*" >&2; exit 1; }

[ -f "$DIST_DIR/index.html" ] || fail "$DIST_DIR has no index.html (not a built web console)"
[ ! -e "$OUT" ] || fail "$OUT already exists; give a new directory"
mkdir -p "$OUT/nginx-trees"

for arch in $ARCHES; do
	case "$arch" in
		amd64) machine=x86_64 ;;
		arm64) machine=aarch64 ;;
		*) fail "no image platform for $arch" ;;
	esac
	set -- "$DEB_DIR"/sysmanage-nginx_*_"$arch".deb
	[ $# -eq 1 ] && [ -f "$1" ] || fail "want exactly one sysmanage-nginx_*_$arch.deb in $DEB_DIR, found: $*"
	deb=$1
	if [ -f "$deb.sha256" ]; then
		want=$(cut -d' ' -f1 "$deb.sha256")
		have=$(sha256sum "$deb" | cut -d' ' -f1)
		[ "$want" = "$have" ] || fail "$deb does not match its .sha256"
	fi
	root=$OUT/nginx-trees/$arch
	mkdir -p "$root"
	dpkg-deb -x "$deb" "$root"
	[ -x "$root/$PREFIX/sbin/nginx" ] || fail "$deb holds no /$PREFIX/sbin/nginx"
	record=$root/$PREFIX/SYSMANAGE-NGINX
	[ -f "$record" ] || fail "$deb holds no build record (/$PREFIX/SYSMANAGE-NGINX)"
	built=$(sed -n 's/^os Linux [^ ]* //p' "$record")
	[ "$built" = "$machine" ] || fail "$deb is filed as $arch but its tree was built for '${built:-unknown}'"
	# Only the tree: the package's own files outside it (unit, logrotate,
	# nginx.conf) and its libexec/ are the host package's, not the image's.
	rm -rf "$root/$PREFIX/libexec"
	find "$root" -mindepth 1 -maxdepth 1 ! -name usr -exec rm -rf {} +
	find "$root/usr" -mindepth 1 -maxdepth 1 ! -name lib -exec rm -rf {} +
	find "$root/usr/lib" -mindepth 1 -maxdepth 1 ! -name sysmanage-nginx -exec rm -rf {} +
	echo "nginx-trees/$arch: $(awk '$1 == "nginx" || $1 == "openssl" { printf "%s %s ", $1, $2 }' "$record")($machine)"
done

mkdir -p "$OUT/frontend-dist"
cp -R "$DIST_DIR/." "$OUT/frontend-dist/"
echo "frontend-dist: $(find "$OUT/frontend-dist" -type f | wc -l) files"
