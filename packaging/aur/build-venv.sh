#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Builds the Arch package's /opt/sysmanage/.venv, which the systemd unit runs
# (/opt/sysmanage/.venv/bin/python -m backend.main).  Run by sysmanage.install
# (post_install, post_upgrade) and, with --if-python-changed, by the pacman
# hook sysmanage-python.hook after Arch's python package is upgraded.
#
# The package used to depend on Arch's python-* packages and build no venv at
# all, so the unit's interpreter did not exist and the list had drifted from
# requirements-prod.txt (pyotp, authlib, webauthn and cbor2 were missing; the
# first three are not in the Arch repositories).  Found 2026-12-22.  Now the
# same as the deb postinst and the RPM %post: hash-pinned (ROADMAP 28.28),
# requirements-lock.txt's exact versions downloaded with --require-hashes,
# every file held to BOTH its SHA-256 and its SHA-512, then installed offline
# from what was checked.  The new environment is built BESIDE the current one
# and swapped in only when complete, so a failed build never leaves an
# installed server without one.
#
# Offline (an air-gapped server): run it with the media's wheels,
#   sudo PIP_NO_INDEX=1 PIP_FIND_LINKS=<folder of wheels> /usr/share/sysmanage/build-venv.sh
#
# Arch's python is a rolling release: a minor upgrade (3.14 -> 3.15) leaves
# a venv whose site-packages the new interpreter does not read.  Hence the
# pacman hook, which rebuilds it when pyvenv.cfg names another version and
# restarts a running server onto it.

set -u

ROOT=/opt/sysmanage
PYTHON=${SYSMANAGE_PYTHON:-/usr/bin/python3}
FROM_HOOK=0

python_minor() {
	"$1" -c 'import sys; print("%d.%d" % sys.version_info[:2])'
}

# The version a venv was made with, from its pyvenv.cfg ("version = 3.14.2"
# or, from Python 3.11 on, also "version_info = ...").
venv_minor() {
	sed -n 's/^version\(_info\)\{0,1\} *= *\([0-9]*\.[0-9]*\).*/\2/p' "$1/pyvenv.cfg" 2>/dev/null | head -n 1
}

if [ "${1:-}" = "--if-python-changed" ]; then
	[ -d "$ROOT/.venv" ] || exit 0
	if [ "$(venv_minor "$ROOT/.venv")" = "$(python_minor "$PYTHON")" ]; then
		exit 0
	fi
	echo "SysManage: Python is now $(python_minor "$PYTHON"); rebuilding $ROOT/.venv"
	FROM_HOOK=1
fi

if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
	echo "ERROR: SysManage needs Python 3.11 or newer ($PYTHON)." >&2
	exit 1
fi

cd "$ROOT" || exit 1
# pip writes no cache: run by the agent's patching, whose unit has
# ProtectHome=yes, /root is read-only (2026-12-12).
export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
rm -rf .venv.new
"$PYTHON" -m venv .venv.new || {
	rm -rf .venv.new
	echo "ERROR: could not create a virtual environment with $PYTHON." >&2
	exit 1
}
# A newer pip is welcome, never required (offline it is not there): the one
# requirements-lock-pip.txt pins, by version and digest.
.venv.new/bin/pip install --quiet --require-hashes -r requirements-lock-pip.txt || true

PINNED=$(mktemp -d /var/tmp/sysmanage-wheels.XXXXXX) || exit 1
if .venv.new/bin/pip download --quiet --require-hashes -d "$PINNED" -r requirements-lock.txt &&
	.venv.new/bin/python -I scripts/requirements_lock.py verify "$PINNED" requirements-lock.txt &&
	.venv.new/bin/pip install --quiet --require-hashes --no-index --find-links "$PINNED" -r requirements-lock.txt; then
	rm -rf "$PINNED"
	rm -rf .venv
	mv .venv.new .venv
	# A venv records its own path in every console script's #! line and in
	# activate: built as .venv.new and moved, they would still name .venv.new.
	for f in .venv/bin/*; do
		if [ ! -f "$f" ] || [ -L "$f" ] || ! grep -qI "$PWD/.venv.new" "$f" 2>/dev/null; then
			continue
		fi
		sed "s|$PWD/\.venv\.new|$PWD/.venv|g" "$f" > "$f.tmp" && cat "$f.tmp" > "$f" && rm -f "$f.tmp"
	done
	echo "SysManage: Python dependencies installed in $ROOT/.venv"
	# The hook's rebuild: a running server moves onto the new environment.
	# (post_upgrade restarts it itself, after migrating the databases.)
	if [ "$FROM_HOOK" -eq 1 ]; then
		systemctl try-restart sysmanage.service >/dev/null 2>&1 || true
	fi
	exit 0
fi
rm -rf "$PINNED" .venv.new
echo "ERROR: the Python dependencies could not be installed (no network?)." >&2
if [ -x .venv/bin/python ]; then
	echo "  The previous environment is kept." >&2
fi
echo "  Offline, run again with the wheels from the installation media:" >&2
echo "  sudo PIP_NO_INDEX=1 PIP_FIND_LINKS=<folder of wheels> /usr/share/sysmanage/build-venv.sh" >&2
exit 1
