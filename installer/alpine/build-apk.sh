#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Builds the sysmanage .apk inside an Alpine container (run as root there):
# the release's build-alpine jobs and prebuild.yml's alpine-wheels job run
# this same file (it was a heredoc in build-and-release.yml until
# 2026-12-30, ROADMAP 28.39).  The container gets the checkout at
# /workspace, the runner-made signing key at /abuild-key and the source
# tarball at /distfiles; VERSION in the environment.  Optional:
#   SYSMANAGE_PREBUILT_WHEELS  wheels made on main to install instead of
#                              compiling them (APKBUILD)
#   SYSMANAGE_SAVE_WHEELS      a folder to copy the wheels compiled here into
#                              (the producer)
set -ex

# Get Alpine version for repository URLs
ALPINE_VER=$(cat /etc/alpine-release | cut -d. -f1,2)
echo "Building on Alpine $ALPINE_VER"

# Enable community repository (required for Python packages)
echo "https://dl-cdn.alpinelinux.org/alpine/v${ALPINE_VER}/main" > /etc/apk/repositories
echo "https://dl-cdn.alpinelinux.org/alpine/v${ALPINE_VER}/community" >> /etc/apk/repositories
cat /etc/apk/repositories

# Update package index
apk update

# Install build dependencies
apk add --no-cache \
  alpine-sdk \
  sudo \
  python3 \
  py3-pip \
  nodejs \
  npm

# Set up abuild user (required for building packages)
adduser -D builder
addgroup builder abuild
echo "builder ALL=(ALL) NOPASSWD: ALL" >> /etc/sudoers

# Create build directory structure
mkdir -p /home/builder/packages
mkdir -p /home/builder/aports/sysutils/sysmanage

# Copy installer files
cp /workspace/installer/alpine/APKBUILD /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/sysmanage.initd /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/openbao.initd /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/sysmanage.confd /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/sysmanage.post-install /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/sysmanage.pre-deinstall /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/restart-helper/sysmanage-restart-helper.sh /home/builder/aports/sysutils/sysmanage/
cp /workspace/installer/alpine/sysmanage-nginx.conf /home/builder/aports/sysutils/sysmanage/

# Update version in APKBUILD
cd /home/builder/aports/sysutils/sysmanage
sed -i "s/^pkgver=.*/pkgver=$VERSION/" APKBUILD

# Fix ownership
chown -R builder:builder /home/builder

# The signing key the runner made natively (installer/alpine/
# abuild-key.sh: abuild-keygen hung under s390x emulation).
sh /workspace/installer/alpine/abuild-key.sh install /abuild-key

# The source tarball the runner packed from this checkout: abuild
# finds it in SRCDEST and never fetches the APKBUILD's GitHub URL.
mkdir -p /var/cache/distfiles
cp /distfiles/*.tar.gz /var/cache/distfiles/
chown -R builder:abuild /var/cache/distfiles

# Generate checksums (of the tarball above)
sudo -u builder abuild checksum

# Build the package with the web UI the build-frontend job built
# (APKBUILD: SYSMANAGE_FRONTEND_DIST).
sudo -u builder env SYSMANAGE_FRONTEND_DIST=/workspace/frontend/dist \
  SYSMANAGE_PREBUILT_WHEELS="${SYSMANAGE_PREBUILT_WHEELS:-}" \
  SYSMANAGE_SAVE_WHEELS="${SYSMANAGE_SAVE_WHEELS:-}" abuild -r

# Find and copy the built package
find /home/builder/packages -name "*.apk" -type f
cp /home/builder/packages/sysutils/"$(uname -m)"/*.apk /workspace/ || \
  cp /home/builder/packages/*/"$(uname -m)"/*.apk /workspace/ || \
  find /home/builder/packages -name "*.apk" -exec cp {} /workspace/ \;

echo "Build complete!"
