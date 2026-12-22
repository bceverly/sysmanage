#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# install-python-linux.sh -- find (or install) the Python the SysManage
# server's virtual environment is built from, and print its path.
#
# The server needs Python 3.11 or newer.  Its dependencies' security fixes
# ship only for 3.11+ (Pillow 13, dnspython 2.9), so on Python 3.10 they
# stay on releases with known, unfixed vulnerabilities -- and the server
# runs uploaded images through Pillow.  Ubuntu 22.04 (jammy) ships 3.10;
# its own python3.11 package is a release candidate (3.11.0~rc1) in
# universe that has never had a security update.
#
# Post-quantum key exchange (ROADMAP 28.18): the server's own outbound
# connections (license phone-home, engine downloads, federation, a remote
# PostgreSQL) use the TLS library its Python links, and only OpenSSL 3.5+
# (or LibreSSL 4.3+) can negotiate X25519MLKEM768.  Ubuntu 24.04, Debian 12,
# SLE 15 and others ship a new enough Python linked to OpenSSL 3.0-3.3.  So
# the system Python is used only when it is 3.11+ AND links such a library
# -- the same rule as the agent's installer/python/pinned_python.py decide --
# and otherwise the server brings its own: a pinned python-build-standalone
# build (OpenSSL 3.5), installed under /opt/sysmanage/python.  No hand-kept
# list of releases: as old releases leave support, fewer servers bundle.
#
# Shipped at /usr/share/sysmanage/python/ (root-owned, like the OpenBAO
# helper: root runs it).
#
# Usage:
#   install-python-linux.sh [--prefix DIR] [--keep-archive DIR] [--python NAME]
#
#   Prints the absolute path of the interpreter to use on stdout; everything
#   else goes to stderr.  Exits nonzero when no suitable Python can be had.
#
#   --prefix DIR        where a bundled Python is installed
#                       (default /opt/sysmanage/python)
#   --keep-archive DIR  also copy the verified archive into DIR (the
#                       air-gap bundle builder uses this to carry it)
#   --python NAME       consider only this system interpreter (the RPM specs
#                       name the one their Requires and vendored wheels are
#                       for), instead of python3, python3.14 ... python3.11
#   --fetch-archive DIR only put the verified pinned archive in DIR and print
#                       its path (a source package that carries it: OBS
#                       builds with no network); with --arch MACHINE, for
#                       that machine (uname -m) instead of this one
#
# Order:
#   1. a system Python that is 3.11+ and links OpenSSL 3.5+ / LibreSSL 4.3+
#      -> use it
#   2. a Python this script installed earlier, still the pinned build
#   3. the pinned archive from $SYSMANAGE_PYTHON_BUNDLE (air-gap bundle)
#   4. the pinned archive downloaded from python-build-standalone's
#      GitHub release
#   5. when no pinned build can be had (offline, or an architecture with no
#      build) but a system Python is 3.11+, that Python, with a warning that
#      the server's outbound connections stay classical: an upgrade must not
#      leave a working server with no environment at all
#   An archive is installed only when its sha256 matches the value pinned
#   below, wherever it came from.  Never pipes a download into a shell.

PBS_TAG="20261201"
PBS_PYTHON="3.12.16"
# The OpenSSL this build carries; kept current with the tag and sums by
# .github/workflows/pinned-python.yml (scripts/pinned_python_refresh.py).
PBS_OPENSSL="3.5.10"
PBS_URL="${SYSMANAGE_PYTHON_URL:-https://github.com/astral-sh/python-build-standalone/releases/download/${PBS_TAG}}"
MIN_MINOR=11

PREFIX="/opt/sysmanage/python"
KEEP_DIR=""
ONLY_PYTHON=""
FETCH_DIR=""
MACHINE="$(uname -m)"
USAGE="[--prefix DIR] [--keep-archive DIR] [--python NAME] [--fetch-archive DIR [--arch MACHINE]]"
BUNDLE_DIR="${SYSMANAGE_PYTHON_BUNDLE:-/opt/sysmanage/installer/python}"

say() { printf '%s\n' "$*" >&2; }
warn() { printf '[!] %s\n' "$*" >&2; }

while [ $# -gt 0 ]; do
	case "$1" in
		--prefix) PREFIX="$2"; shift 2 ;;
		--keep-archive) KEEP_DIR="$2"; shift 2 ;;
		--python) ONLY_PYTHON="$2"; shift 2 ;;
		--fetch-archive) FETCH_DIR="$2"; shift 2 ;;
		--arch) MACHINE="$2"; shift 2 ;;
		-h|--help) say "usage: $0 $USAGE"; exit 0 ;;
		*) say "usage: $0 $USAGE"; exit 2 ;;
	esac
done

# The pinned archive and its sha256 for this machine's architecture.
# From SHA256SUMS of release $PBS_TAG.
case "$MACHINE" in
	x86_64|amd64)
		TRIPLE="x86_64-unknown-linux-gnu"
		SHA256="9c494efad4224aa6f6ed2e0083ff26abd2a743c6698451fd99758974b453a617" ;;
	aarch64|arm64)
		TRIPLE="aarch64-unknown-linux-gnu"
		SHA256="75e8448caee1ad84d8ed3b923e7f48046da746b5f944acc9ff0834b5d27d4f67" ;;
	riscv64)
		TRIPLE="riscv64-unknown-linux-gnu"
		SHA256="5e31caf16e111dd1091f8b29c2be0365a2d781925349d744ebed9d0838b1b88f" ;;
	ppc64le)
		TRIPLE="ppc64le-unknown-linux-gnu"
		SHA256="cf7bcf2572b4359fcba981b78ad375b31a96f702f95ff1b1e0a2f910940d8e0d" ;;
	s390x)
		TRIPLE="s390x-unknown-linux-gnu"
		SHA256="071d727a9e8db61b25083b3ee2e38d090d6a4ac894daf05e3f7b290dc2948f15" ;;
	*)
		TRIPLE=""
		SHA256="" ;;
esac
ARCHIVE="cpython-${PBS_PYTHON}+${PBS_TAG}-${TRIPLE}-install_only_stripped.tar.gz"
STAMP="$PREFIX/.sysmanage-python"

# 1. A system Python new enough AND linked to a TLS library that can do
#    post-quantum key exchange.  The probe prints "MAJOR MINOR" and
#    ssl.OPENSSL_VERSION; the decision is made here, in the shell.
PROBE='import ssl, sys; print(sys.version_info[0], sys.version_info[1]); print(ssl.OPENSSL_VERSION)'

# probe PYTHON -> P_MAJOR, P_MINOR, P_LIB; nonzero when it is no working Python
probe() {
	out="$("$1" -I -c "$PROBE" 2>/dev/null)" || return 1
	first="$(printf '%s\n' "$out" | sed -n 1p)"
	P_MAJOR="${first%% *}"
	P_MINOR="${first#* }"
	P_LIB="$(printf '%s\n' "$out" | sed -n 2p)"
	case "$P_MAJOR" in ''|*[!0-9]*) return 1 ;; esac
	case "$P_MINOR" in ''|*[!0-9]*) return 1 ;; esac
	return 0
}

new_enough() {
	[ "$P_MAJOR" -gt 3 ] || { [ "$P_MAJOR" -eq 3 ] && [ "$P_MINOR" -ge "$MIN_MINOR" ]; }
}

# OpenSSL 3.5+ or LibreSSL 4.3+ ("OpenSSL 3.0.13 30 Jan 2024" is not).
library_capable() {
	case "$1" in
		"OpenSSL "*) floor_major=3; floor_minor=5 ;;
		"LibreSSL "*) floor_major=4; floor_minor=3 ;;
		*) return 1 ;;
	esac
	version="${1#* }"
	version="${version%% *}"
	lib_major="${version%%.*}"
	rest="${version#*.}"
	lib_minor="${rest%%[!0-9]*}"
	case "$lib_major" in ''|*[!0-9]*) return 1 ;; esac
	case "$lib_minor" in ''|*[!0-9]*) return 1 ;; esac
	[ "$lib_major" -gt "$floor_major" ] ||
		{ [ "$lib_major" -eq "$floor_major" ] && [ "$lib_minor" -ge "$floor_minor" ]; }
}

FALLBACK=""
FALLBACK_LIB=""
# 5. The last resort, when no pinned build can be had.
use_fallback() {
	[ -n "$FALLBACK" ] || return 1
	warn "using $FALLBACK ($FALLBACK_LIB) instead: SysManage works, but its"
	warn "outbound connections (license, engine downloads, federation) stay"
	warn "classical, without post-quantum key exchange."
	if [ -n "$TRIPLE" ]; then
		warn "To move to the pinned Python, put $ARCHIVE"
		warn "in $BUNDLE_DIR (or restore network access) and reinstall SysManage."
	fi
	printf '%s\n' "$FALLBACK"
	exit 0
}

if [ -z "$FETCH_DIR" ]; then
	CANDIDATES="python3 python3.14 python3.13 python3.12 python3.11"
	[ -n "$ONLY_PYTHON" ] && CANDIDATES="$ONLY_PYTHON"
	for candidate in $CANDIDATES; do
		path="$(command -v "$candidate" 2>/dev/null)" || continue
		probe "$path" || continue
		new_enough || continue
		if library_capable "$P_LIB"; then
			say "Server Python: $path (Python $P_MAJOR.$P_MINOR, $P_LIB: post-quantum capable)"
			printf '%s\n' "$path"
			exit 0
		fi
		if [ -z "$FALLBACK" ]; then
			FALLBACK="$path"
			FALLBACK_LIB="$P_LIB"
		fi
	done

	if [ -n "$FALLBACK" ]; then
		say "$FALLBACK links $FALLBACK_LIB: no post-quantum key exchange (needs"
		say "OpenSSL 3.5+ or LibreSSL 4.3+), so SysManage uses its pinned Python $PBS_PYTHON (OpenSSL $PBS_OPENSSL)"
	fi

	if [ -z "$TRIPLE" ]; then
		warn "there is no bundled Python for the $MACHINE architecture."
		use_fallback
		warn "this system's Python is older than 3.$MIN_MINOR."
		warn "Install Python 3.$MIN_MINOR or newer as python3, then reinstall SysManage."
		exit 1
	fi

	# 2. Installed earlier, and still the pinned build.
	if [ -x "$PREFIX/bin/python3" ] && [ "$(cat "$STAMP" 2>/dev/null)" = "$ARCHIVE" ]; then
		printf '%s\n' "$PREFIX/bin/python3"
		exit 0
	fi
elif [ -z "$TRIPLE" ]; then
	warn "there is no pinned Python for the $MACHINE architecture."
	exit 1
fi

sha256_of() {
	if command -v sha256sum >/dev/null 2>&1; then
		sha256sum "$1" | awk '{print $1}'
	elif command -v openssl >/dev/null 2>&1; then
		openssl dgst -sha256 "$1" | awk '{print $NF}'
	else
		return 1
	fi
}

download() {
	if command -v curl >/dev/null 2>&1; then
		curl -fsSL --retry 3 --connect-timeout 20 -o "$2" "$1"
	elif command -v wget >/dev/null 2>&1; then
		wget -q -T 20 -t 3 -O "$2" "$1"
	else
		warn "neither curl nor wget is installed; cannot download Python"
		return 1
	fi
}

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

# 3. The air-gap bundle's copy, else 4. the release download.
if [ -f "$BUNDLE_DIR/$ARCHIVE" ]; then
	say "Using the bundled Python $PBS_PYTHON ($BUNDLE_DIR)"
	cp "$BUNDLE_DIR/$ARCHIVE" "$WORK/$ARCHIVE" || exit 1
else
	say "Downloading Python $PBS_PYTHON"
	if ! download "$PBS_URL/$ARCHIVE" "$WORK/$ARCHIVE"; then
		warn "could not download $PBS_URL/$ARCHIVE"
		warn "On a machine without internet access, use the air-gap bundle, or"
		warn "copy that file into $BUNDLE_DIR and reinstall SysManage."
		use_fallback
		exit 1
	fi
fi

actual="$(sha256_of "$WORK/$ARCHIVE")" || {
	warn "no sha256 tool (sha256sum or openssl) available; refusing to install Python unverified"
	use_fallback
	exit 1
}
if [ "$actual" != "$SHA256" ]; then
	warn "$ARCHIVE has sha256 $actual, expected $SHA256; refusing to install it"
	use_fallback
	exit 1
fi

if [ -n "$FETCH_DIR" ]; then
	mkdir -p "$FETCH_DIR" && cp "$WORK/$ARCHIVE" "$FETCH_DIR/" || exit 1
	printf '%s\n' "$FETCH_DIR/$ARCHIVE"
	exit 0
fi

# Unpack beside the prefix, then swap it in, so a failure halfway never
# leaves a broken interpreter where a working one was.
parent="$(dirname "$PREFIX")"
mkdir -p "$parent" || exit 1
NEW="$(mktemp -d "$parent/.python-new.XXXXXX")" || exit 1
if ! tar -xzf "$WORK/$ARCHIVE" -C "$NEW" || [ ! -x "$NEW/python/bin/python3" ]; then
	warn "could not unpack $ARCHIVE"
	rm -rf "$NEW"
	use_fallback
	exit 1
fi
printf '%s\n' "$ARCHIVE" > "$NEW/python/.sysmanage-python"
rm -rf "$PREFIX.old"
[ -e "$PREFIX" ] && mv "$PREFIX" "$PREFIX.old"
if ! mv "$NEW/python" "$PREFIX"; then
	warn "could not install Python in $PREFIX"
	[ -e "$PREFIX.old" ] && mv "$PREFIX.old" "$PREFIX"
	rm -rf "$NEW"
	use_fallback
	exit 1
fi
rm -rf "$NEW" "$PREFIX.old"

if [ -n "$KEEP_DIR" ]; then
	mkdir -p "$KEEP_DIR" && cp "$WORK/$ARCHIVE" "$KEEP_DIR/" || exit 1
fi

say "Installed Python $PBS_PYTHON in $PREFIX"
printf '%s\n' "$PREFIX/bin/python3"
