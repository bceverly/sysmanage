#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Package a build-nginx.sh tree (Alpine, musl) as the sysmanage-nginx apk.
# Runs as root in an Alpine container of the tree's processor (abuild packs
# for the machine it runs on).
#
#   package-alpine.sh TREE.tar.gz VERSION OUTDIR
#
# Signed with a key made for this build, as the server's apk is; the
# release job re-signs both with the project's key (sysmanage-release,
# scripts/sign-release-packages.sh), which hosts trust in /etc/apk/keys.

set -eu

[ $# -eq 3 ] || { echo "usage: $0 TREE.tar.gz VERSION OUTDIR" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
TREE=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
VERSION=$2
mkdir -p "$3"
OUTDIR=$(cd "$3" && pwd)

apk add --no-cache alpine-sdk sudo >/dev/null
id builder >/dev/null 2>&1 || { adduser -D builder; addgroup builder abuild; }
echo "builder ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/builder

B=/home/builder/aports/sysutils/sysmanage-nginx
rm -rf "$B" /home/builder/packages
mkdir -p "$B"
cp "$HERE/alpine/APKBUILD" "$HERE"/alpine/sysmanage-nginx.* "$B/"
cp "$HERE/files/nginx.conf.in" "$HERE/files/sysmanage-nginx.initd" "$HERE/files/takeover.sh" "$B/"
cp "$TREE" "$B/sysmanage-nginx-tree.tar.gz"
sed -i "s/^pkgver=.*/pkgver=$VERSION/" "$B/APKBUILD"
chown -R builder:builder /home/builder
# The runner's natively made key when mounted (abuild-keygen hung under
# s390x emulation), else abuild-keygen.
sh "$HERE/../alpine/abuild-key.sh" install /abuild-key >/dev/null 2>&1
cd "$B"
sudo -u builder abuild checksum >/dev/null
sudo -u builder abuild -r
# abuild exits 0 without packing when the APKBUILD's arch= does not name
# this processor ("Package not available for the target architecture").
[ -d /home/builder/packages ] || {
	echo "package-alpine.sh: abuild made no package for $(apk --print-arch); is it in alpine/APKBUILD's arch=?" >&2
	exit 1
}
find /home/builder/packages -name "sysmanage-nginx-$VERSION-r0.apk" -exec cp {} "$OUTDIR/" \;
ls "$OUTDIR/sysmanage-nginx-$VERSION-r0.apk"
