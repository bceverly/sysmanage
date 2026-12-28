#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# airgap_release_check.sh FILE URL
#
# Holds a file the air-gap builder's containers downloaded from the product's
# GitHub release (scripts/buildAirGapBundle.sh mounts this script at
# /release-check/airgap_release_check.sh) to the same checks as the files the
# builder takes itself:
#   * when the release has ML-DSA-87 signed checksum lists (SHA512SUMS*.txt,
#     verified by the builder before any container starts and mounted at
#     /release-check/sha512sums.txt), FILE must be listed there with the same
#     SHA-512;
#   * every checksum sidecar the release publishes for it (.sha512, and the
#     transition's .sha256, from /release.json) must match.
# A file that fails is deleted and the script exits 1, so the container's
# set -e stops the platform's build.  Release files only: an OS repository's
# packages are checked by the OS's own package manager.

set -eu

[ $# -eq 2 ] || { echo "usage: $0 FILE URL" >&2; exit 2; }
FILE=$1
NAME=${2##*/}
DIR=$(dirname "$0")
LIST=${RELEASE_SHA512SUMS:-$DIR/sha512sums.txt}
RELEASE=${RELEASE_JSON_FILE:-/release.json}

refuse() {
	echo "[release-check] $NAME: $* -- refused" >&2
	rm -f "$FILE"
	exit 1
}

[ -f "$FILE" ] || refuse "not downloaded"
CHECKED=0

if [ -s "$LIST" ]; then
	WANT=$(awk -v n="$NAME" '{ f = $2; sub(/^\*/, "", f); sub(/^\.\//, "", f) } f == n { print $1; exit }' "$LIST")
	[ -n "$WANT" ] || refuse "not in the release's signed checksum lists"
	GOT=$(sha512sum "$FILE" | awk '{print $1}')
	[ "$GOT" = "$WANT" ] || refuse "does not match the release's signed checksum list"
	CHECKED=1
fi

for BITS in 512 256; do
	SUM_URL=$(jq -r --arg n "$NAME.sha$BITS" '.assets[] | select(.name == $n) | .browser_download_url' "$RELEASE" | head -1)
	[ -n "$SUM_URL" ] || continue
	WANT=$(curl -fsSL "$SUM_URL" | awk '{print $1; exit}') || WANT=""
	GOT=$("sha${BITS}sum" "$FILE" | awk '{print $1}')
	[ "$GOT" = "$WANT" ] || refuse "does not match its .sha$BITS in the release"
	CHECKED=1
done
if [ "$CHECKED" = 1 ]; then
	echo "[release-check] $NAME: checked against the release's checksums"
else
	echo "[release-check] WARNING: $NAME: the release publishes no checksum for it (an older release); not checked" >&2
fi
