#!/usr/bin/env bash
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# install-osslsigncode.sh -- put the osslsigncode the air-gap media build
# requires (scripts/airgap_authenticode.sh OSSLSIGNCODE_VERSION) on this
# build host.  buildAirGapBundle.sh checks the Authenticode signatures of the
# Windows files it stages with it, and refuses to build the Windows part
# without it.
#
#   scripts/install-osslsigncode.sh            # as a user with sudo
#   PREFIX=$HOME/.local scripts/install-osslsigncode.sh   # no root needed
#
# 1. Already installed at that version or newer: nothing to do.
# 2. The distribution's package (apt, dnf, zypper) when it is new enough.
# 3. Otherwise built from the release's source archive, held to the SHA-256
#    below (a mismatch is refused), and installed into PREFIX (/usr/local).
#    Needs cmake, a C compiler and the OpenSSL, libcurl and zlib headers.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/airgap_authenticode.sh
source "$HERE/airgap_authenticode.sh"

OSSLSIGNCODE_SRC_URL="https://github.com/mtrojnar/osslsigncode/archive/refs/tags/${OSSLSIGNCODE_VERSION}.tar.gz"
OSSLSIGNCODE_SRC_SHA256="ee95638b8bec0c019ddf28cb14988645abbd180dcd017536338b7d0d5eaaea96"
PREFIX="${PREFIX:-/usr/local}"
WORK="${WORK:-${XDG_CACHE_HOME:-$HOME/.cache}/osslsigncode-build}"

if authenticode_check_tool 2>/dev/null; then
  echo "osslsigncode $(osslsigncode --version | head -1 | awk '{print $2}') is already installed."
  exit 0
fi

SUDO=""
[[ $(id -u) -ne 0 ]] && SUDO="sudo"

_new_enough() {
  [[ -n "$1" && "$(printf '%s\n%s\n' "$OSSLSIGNCODE_VERSION" "$1" | sort -V | head -1)" == "$OSSLSIGNCODE_VERSION" ]]
}

if [[ "$PREFIX" == /usr/local ]]; then
  candidate=""
  if command -v apt-cache >/dev/null 2>&1; then
    candidate=$(apt-cache policy osslsigncode 2>/dev/null | sed -n 's/^ *Candidate: *\([0-9.]*\).*/\1/p')
    if _new_enough "$candidate"; then
      $SUDO apt-get install -y osslsigncode && authenticode_check_tool && exit 0
    fi
  elif command -v dnf >/dev/null 2>&1; then
    candidate=$(dnf -q repoquery --qf '%{version}' osslsigncode 2>/dev/null | sort -V | tail -1)
    if _new_enough "$candidate"; then
      $SUDO dnf install -y osslsigncode && authenticode_check_tool && exit 0
    fi
  elif command -v zypper >/dev/null 2>&1; then
    candidate=$(zypper -q info osslsigncode 2>/dev/null | sed -n 's/^Version *: *\([0-9.]*\).*/\1/p')
    if _new_enough "$candidate"; then
      $SUDO zypper -n install osslsigncode && authenticode_check_tool && exit 0
    fi
  fi
  echo "The distribution's osslsigncode (${candidate:-none}) is older than ${OSSLSIGNCODE_VERSION}; building it from source."
fi

for tool in cmake cc curl tar sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf '%s\n' "$tool is missing; it is needed to build osslsigncode." \
      "Debian/Ubuntu: sudo apt-get install cmake build-essential libssl-dev libcurl4-openssl-dev zlib1g-dev" \
      "Fedora/RHEL:   sudo dnf install cmake gcc openssl-devel libcurl-devel zlib-devel" >&2
    exit 1
  }
done

mkdir -p "$WORK"
archive="$WORK/osslsigncode-${OSSLSIGNCODE_VERSION}.tar.gz"
curl -fsSL -o "$archive" "$OSSLSIGNCODE_SRC_URL"
got=$(sha256sum "$archive" | cut -d' ' -f1)
if [[ "$got" != "$OSSLSIGNCODE_SRC_SHA256" ]]; then
  rm -f "$archive"
  echo "osslsigncode source refused: SHA-256 $got is not the pinned $OSSLSIGNCODE_SRC_SHA256." >&2
  exit 1
fi
rm -rf "$WORK/src" && mkdir -p "$WORK/src"
tar -xzf "$archive" -C "$WORK/src" --strip-components=1
cmake -S "$WORK/src" -B "$WORK/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" >/dev/null
cmake --build "$WORK/build" -j "$(nproc 2>/dev/null || echo 2)" >/dev/null
if [[ -w "$PREFIX" || "$PREFIX" == "$HOME"* ]]; then
  cmake --install "$WORK/build" >/dev/null
else
  $SUDO cmake --install "$WORK/build" >/dev/null
fi
export PATH="$PREFIX/bin:$PATH"
authenticode_check_tool
echo "osslsigncode ${OSSLSIGNCODE_VERSION} installed in $PREFIX/bin (add it to PATH if it is not there)."
