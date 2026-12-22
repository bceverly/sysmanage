#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Build the OpenBSD server package from the port in installer/openbsd, fully
# offline from the pre-built "libs" distfile, on an OpenBSD machine of the
# target release and processor.  One recipe for CI (job
# build-openbsd-packages: vmactions on amd64, arm64 and riscv64) and for lab
# hardware (powerpc64, which no CI image runs; ROADMAP 28.25).  Run as root
# from the repository root:
#
#   sh installer/bsd-lab/openbsd-package.sh VERSION OPENBSD_VERSION LIBS_DIR OUT_DIR
#
#   LIBS_DIR  holds sysmanage-VERSION-openbsd.tar.gz (job build-openbsd-libs,
#             or https://repo.sysmanage.org/server/openbsd/ after a release)
#             and, from CI, its distinfo; without one, `make makesum`
#             writes it from that file
#   OUT_DIR   receives sysmanage-VERSION-openbsdNN.tgz on amd64 and
#             sysmanage-VERSION-openbsdNN-<uname -m>.tgz on every other
#             processor (arm64, riscv64, powerpc64)

set -eu

[ $# -eq 4 ] || { sed -n '13,20p' "$0" >&2; exit 2; }
VERSION=${1#v}
OPENBSD_VERSION=$2
LIBS=$(cd "$3" && pwd)
OUT=$(mkdir -p "$4" && cd "$4" && pwd)
SRC=$(pwd)
NODOT=$(echo "$OPENBSD_VERSION" | tr -d '.')
ARCH=$(uname -m)
SUFFIX=""
[ "$ARCH" = amd64 ] || SUFFIX="-$ARCH"
export FETCH_PACKAGES=
echo "=== sysmanage $VERSION on OpenBSD $OPENBSD_VERSION ($ARCH)"

# -4 is LOAD-BEARING.  QEMU's user-mode network does not route IPv6, and
# ftp(1) resolving the mirror's AAAA first fails with "No route to host"
# (broke the 7.8 and 7.9 release jobs on 2026-08-25).  cdn.openbsd.org
# first: ftp.openbsd.org refused every connection on 2026-12-03.
rm -f /tmp/ports.tar.gz
for PORTS_HOST in cdn.openbsd.org ftp.openbsd.org; do
	ftp -4 -o /tmp/ports.tar.gz "https://$PORTS_HOST/pub/OpenBSD/$OPENBSD_VERSION/ports.tar.gz" && break
	rm -f /tmp/ports.tar.gz
done
[ -s /tmp/ports.tar.gz ] || { echo "ERROR: ports.tar.gz could not be fetched from any mirror"; exit 1; }
tar xzf /tmp/ports.tar.gz -C /usr && rm /tmp/ports.tar.gz

# Stage the port with the pre-built distinfo (ship exactly this).
PORT_DIR=/usr/ports/mystuff/www/sysmanage
rm -rf "$PORT_DIR"
mkdir -p "$PORT_DIR"
cp "$SRC/installer/openbsd/Makefile" "$PORT_DIR/"
cp -r "$SRC/installer/openbsd/files" "$PORT_DIR/" 2>/dev/null || true
cp -r "$SRC/installer/openbsd/pkg" "$PORT_DIR/" 2>/dev/null || true
[ -f "$LIBS/distinfo" ] && cp "$LIBS/distinfo" "$PORT_DIR/distinfo"
cd "$PORT_DIR"
sed -i "s/^V =.*/V = ${VERSION}/" Makefile
sed -i "s/^REVISION.*=.*/REVISION = 0/" Makefile

# Place the pre-built distfile in DISTDIR (the offline "fetch").
DISTDIR=$(make show=DISTDIR)
mkdir -p "$DISTDIR"
cp "$LIBS/sysmanage-${VERSION}-openbsd.tar.gz" "$DISTDIR/"
[ -f distinfo ] || make makesum

# Fully offline: checksum -> extract -> fake -> PLIST -> package.
make checksum
make extract
make fake
make update-plist 2>&1 || echo "update-plist had warnings"
make package

PKG_FILE=$(find /usr/ports/packages /usr/packages -name "sysmanage-*.tgz" -type f 2>/dev/null | grep -v 'sysmanage-agent' | grep -v 'sysmanage-nginx' | head -1)
[ -n "$PKG_FILE" ] || { echo "ERROR: package not found"; exit 1; }
tar ztf "$PKG_FILE" > /tmp/pc.txt
grep -q 'share/sysmanage/frontend/index.html' /tmp/pc.txt || { echo "ERROR: no frontend"; exit 1; }
grep -q 'libexec/sysmanage/pip-packages/fastapi' /tmp/pc.txt || { echo "ERROR: no pip bundle"; exit 1; }
grep -q 'libexec/sysmanage/pip-packages/psycopg_c/pq' /tmp/pc.txt || { echo "ERROR: no compiled psycopg-c (the slow pure-Python driver would be used)"; exit 1; }
grep -q 'libexec/sysmanage/backend/main.py' /tmp/pc.txt || { echo "ERROR: no backend"; exit 1; }
grep -q '^bin/sysmanage-migrate$' /tmp/pc.txt || { echo "ERROR: no sysmanage-migrate (operators would be back to a hand-set PYTHONPATH)"; exit 1; }
cp "$PKG_FILE" "$OUT/sysmanage-${VERSION}-openbsd${NODOT}${SUFFIX}.tgz"
ls -la "$OUT"/*.tgz
