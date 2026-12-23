#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# The Python files an offline install of a SysManage server or agent package
# needs, every one hash-pinned (ROADMAP 28.28).  Run by buildAirGapBundle.sh
# and the ISO builders (buildAgentIso.sh, buildServerIso.sh), on the build
# host or inside the target's container, with the Python the package's
# postinst will use:
#
#   [LOCK_OPTIONAL=1] airgap_pinned_wheels.sh PYTHON LOCK OUT [PIP_LOCK]
#
#   LOCK      the package's requirements-lock.txt (refused when absent: a
#             package built before the lock cannot be installed hash-pinned)
#   PIP_LOCK  the package's requirements-lock-pip.txt (default: ours)
#   OUT       receives the files: what the postinst's
#             `pip download --require-hashes -r requirements-lock.txt` takes
#             offline (PIP_NO_INDEX=1 PIP_FIND_LINKS=OUT), plus pip's wheel
#
# 1. pip's wheel from PIP_LOCK, held to BOTH its digests (requirements_lock.py
#    verify), and every later step runs THAT pip (python PIP.whl/pip): the
#    distribution's pip may be too old for --build-constraint.
# 2. The lock's files for this interpreter and platform.  A project with no
#    wheel here comes as its sdist; pip prepares its metadata in an isolated
#    build environment whose tools come from requirements-lock-build.txt
#    (--build-constraint: pip then hash-checks every build dependency).
# 3. Where any sdist came, the build tools themselves, so the offline target
#    can build it from OUT.
# Each set is checked against both digests of its own lock before it is
# copied into OUT (one project version may be pinned in two locks, which
# requirements_lock.py verify refuses in one call).
set -eu

if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
	echo "usage: $0 PYTHON LOCK OUT [PIP_LOCK]" >&2
	exit 2
fi
PY=$1
LOCK=$2
OUT=$3
HERE=$(cd "$(dirname "$0")" && pwd)
# Its companions: beside it in a staged folder (buildAirGapBundle.sh mounts
# one into each container), else where the repository keeps them.
LOCKS=$HERE
[ -f "$LOCKS/requirements-lock-build.txt" ] || LOCKS=$(dirname "$HERE")
PIP_LOCK=${4:-$LOCKS/requirements-lock-pip.txt}
BUILD_LOCK=$LOCKS/requirements-lock-build.txt
CHECK="$HERE/requirements_lock.py"

# LOCK_OPTIONAL=1 (the agent): its deb and RPM carry their venv, built when
# the package was, so a package from before the lock needs no Python files
# on the media; nothing unpinned is fetched for it either way.
if [ ! -s "$LOCK" ] && [ "${LOCK_OPTIONAL:-0}" = "1" ]; then
	echo "airgap_pinned_wheels: the package carries no requirements-lock.txt;" \
		"it installs from the venv it carries, so the media holds no Python files"
	mkdir -p "$OUT"
	exit 0
fi
if [ ! -s "$LOCK" ]; then
	echo "ERROR: the package carries no requirements-lock.txt, so its Python" >&2
	echo "dependencies cannot be fetched hash-pinned.  1. Build the media from" >&2
	echo "a newer release (releases from late December 2026 on carry the lock)." >&2
	exit 1
fi
[ -s "$PIP_LOCK" ] || PIP_LOCK=$LOCKS/requirements-lock-pip.txt
mkdir -p "$OUT"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# 1. The pinned pip.
"$PY" -m pip download --quiet --disable-pip-version-check --no-deps \
	--require-hashes --only-binary=:all: -d "$WORK/pip" -r "$PIP_LOCK"
"$PY" -I "$CHECK" verify "$WORK/pip" "$PIP_LOCK"
set -- "$WORK"/pip/pip-*.whl
[ -f "$1" ] || {
	echo "ERROR: no pip wheel downloaded from $PIP_LOCK" >&2
	exit 1
}
PIP_WHEEL=$1

# 2. The lock's files.
"$PY" "$PIP_WHEEL/pip" download --quiet --disable-pip-version-check \
	--require-hashes --build-constraint "$BUILD_LOCK" \
	-d "$WORK/lock" -r "$LOCK"
"$PY" -I "$CHECK" verify "$WORK/lock" "$LOCK"

# 3. The build tools, when the target has something to build.
if ls "$WORK"/lock/*.tar.gz "$WORK"/lock/*.zip >/dev/null 2>&1; then
	"$PY" "$PIP_WHEEL/pip" download --quiet --disable-pip-version-check \
		--no-deps --require-hashes --build-constraint "$BUILD_LOCK" \
		-d "$WORK/build" -r "$BUILD_LOCK"
	"$PY" -I "$CHECK" verify "$WORK/build" "$BUILD_LOCK"
	cp "$WORK"/build/* "$OUT"/
fi
cp "$WORK"/lock/* "$OUT"/
cp "$PIP_WHEEL" "$OUT"/
echo "airgap_pinned_wheels: $(find "$OUT" -maxdepth 1 -type f | wc -l) files in $OUT, each held to both digests"
