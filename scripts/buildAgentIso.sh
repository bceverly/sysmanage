#!/usr/bin/env bash
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# buildAgentIso.sh -- Build an offline-install ISO for sysmanage-agent
# containing:
#   * the latest sysmanage-agent .deb from the Launchpad PPA
#   * every apt dependency the .deb declares (recursive closure)
#   * every Python file the postinst's venv needs (requirements-lock.txt, hash-pinned)
# so the whole install can run on an air-gapped Ubuntu host.
#
# Output (both in /tmp by default):
#   /tmp/sysmanage-agent_<version>_<arch>.deb
#   /tmp/sysmanage-agent_<version>_<arch>-bundle.iso
#
# IMPORTANT: this script must be run on a host that matches the target
# in BOTH dimensions:
#   * Ubuntu release  -- apt-get download grabs the host's archive versions
#   * Python version  -- pip download grabs wheels for the host's Python
# If you run it on a different release/Python, the resulting bundle
# won't install on the target.  The simplest setup: SSH into the
# ``sysmanage-online`` VM from buildAirGapTestNetwork.sh and run there.
#
# To mount on the air-gap agent VM:
#   virsh -c qemu:///system change-media sysmanage-private-agent <target> \
#       /tmp/sysmanage-agent_<version>_<arch>-bundle.iso --update --live
#
# (sysmanage-private-agent has no internet by design, same as
# sysmanage-airgap -- both consume the same offline-bundle pattern.)
#
# Then follow the README.txt embedded in the ISO root.
#
# Tunables (override via env):
#   UBUNTU_RELEASE  Ubuntu codename to pull from PPA (default: resolute)
#   ARCH            Debian arch (default: amd64)
#   DEST_DIR        Where to put outputs (default: /tmp)
#   ISO_LABEL       Volume label for the ISO (default: SYSMANAGE-AGENT)
#   PYTHON_BIN      Python interpreter for pip download (default: python3)
#
# Requires: curl, gunzip, awk, dpkg-deb, apt-cache, apt-get, lsb_release,
# pip, plus one of xorrisofs / genisoimage / mkisofs.

set -euo pipefail

UBUNTU_RELEASE="${UBUNTU_RELEASE:-resolute}"
ARCH="${ARCH:-amd64}"
DEST_DIR="${DEST_DIR:-/tmp}"
ISO_LABEL="${ISO_LABEL:-SYSMANAGE-AGENT}"
PPA_URL_BASE="https://ppa.launchpadcontent.net/bceverly/sysmanage-agent/ubuntu"
PYTHON_BIN="${PYTHON_BIN:-python3}"

# Package-specific config (the only block that differs between this
# script and buildServerIso.sh).
PKG_NAME="sysmanage-agent"
REQ_PATH_IN_DEB="./opt/sysmanage-agent/requirements-prod.txt"

log()  { printf '\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# Pre-flight
# ---------------------------------------------------------------------------

for cmd in curl gunzip awk dpkg-deb apt-cache apt-get lsb_release "$PYTHON_BIN"; do
  command -v "$cmd" >/dev/null 2>&1 || die "missing required tool: $cmd"
done
"$PYTHON_BIN" -m pip --version >/dev/null 2>&1 \
  || die "$PYTHON_BIN -m pip is not available (install python3-pip)"

ISO_TOOL=""
for candidate in xorrisofs genisoimage mkisofs; do
  if command -v "$candidate" >/dev/null 2>&1; then
    ISO_TOOL="$candidate"; break
  fi
done
[[ -n "$ISO_TOOL" ]] || die "no ISO builder found.  sudo apt install xorriso"

HOST_RELEASE="$(lsb_release -cs 2>/dev/null || echo unknown)"
if [[ "$HOST_RELEASE" != "$UBUNTU_RELEASE" ]]; then
  warn "host release '$HOST_RELEASE' != target '$UBUNTU_RELEASE'"
  warn "apt .debs in the bundle may not match the air-gap target's archive."
  warn "Consider running this on a '$UBUNTU_RELEASE' host (e.g. sysmanage-online)."
fi

# ---------------------------------------------------------------------------
# 1. Discover the latest .deb from the PPA's Packages.gz index
# ---------------------------------------------------------------------------

INDEX_URL="${PPA_URL_BASE}/dists/${UBUNTU_RELEASE}/main/binary-${ARCH}/Packages.gz"
log "Querying ${INDEX_URL}"

DEB_REL_PATH="$(
  curl -fsSL "$INDEX_URL" \
    | gunzip \
    | awk -v pkg="$PKG_NAME" '
        $0 == "Package: " pkg {found=1}
        found && /^$/ {found=0}
        found && /^Filename:/ {print $2}' \
    | sort -V \
    | tail -1
)"

[[ -n "$DEB_REL_PATH" ]] \
  || die "no $PKG_NAME package found in ${UBUNTU_RELEASE}/${ARCH}.
Try a different UBUNTU_RELEASE or wait for Launchpad to finish publishing."

DEB_URL="${PPA_URL_BASE}/${DEB_REL_PATH}"
DEB_NAME="$(basename "$DEB_REL_PATH")"
DEB_PATH="${DEST_DIR}/${DEB_NAME}"
ISO_PATH="${DEST_DIR}/${DEB_NAME%.deb}-bundle.iso"

# ---------------------------------------------------------------------------
# 2. Download the main .deb
# ---------------------------------------------------------------------------

log "Downloading ${DEB_NAME}"
curl -fsSL --progress-bar -o "$DEB_PATH" "$DEB_URL"

# ---------------------------------------------------------------------------
# 3. Stage + extract requirements-lock.txt
# ---------------------------------------------------------------------------

STAGE="$(mktemp -d -t sysmanage-agent-iso-XXXXXX)"
trap 'rm -rf "$STAGE"' EXIT
cp "$DEB_PATH" "$STAGE/"

# The package's hash-pinned lock (ROADMAP 28.28) and its pip pin: what its
# postinst installs, so what the media must carry.
LOCK_FILE="$STAGE/requirements-lock.txt"
PIP_LOCK_FILE="$STAGE/requirements-lock-pip.txt"
LOCK_DIR_IN_DEB="$(dirname "$REQ_PATH_IN_DEB")"
log "Extracting $LOCK_DIR_IN_DEB/requirements-lock.txt from the .deb"
dpkg-deb --fsys-tarfile "$DEB_PATH" | tar -xO "$LOCK_DIR_IN_DEB/requirements-lock.txt" > "$LOCK_FILE" 2>/dev/null \
  || die "couldn't extract $LOCK_DIR_IN_DEB/requirements-lock.txt from $DEB_NAME (a package built before the lock cannot be bundled hash-pinned)"
[[ -s "$LOCK_FILE" ]] || die "extracted requirements-lock.txt is empty"
dpkg-deb --fsys-tarfile "$DEB_PATH" | tar -xO "$LOCK_DIR_IN_DEB/requirements-lock-pip.txt" > "$PIP_LOCK_FILE" 2>/dev/null || true
log "requirements-lock.txt: $(grep -cE '^[a-zA-Z0-9]' "$LOCK_FILE") pinned projects"

# ---------------------------------------------------------------------------
# 4. apt-get download -- recursive deps of the .deb's Depends: line
# ---------------------------------------------------------------------------

APT_DEPS_DIR="$STAGE/apt-deps"
mkdir -p "$APT_DEPS_DIR"

log "Computing recursive apt dependency closure"
DIRECT_DEPS="$(
  dpkg-deb -f "$DEB_PATH" Depends \
    | tr ',' '\n' \
    | awk '{print $1}' \
    | grep -v '^\${' \
    | grep -vE '^$' \
    | sort -u
)"
log "Direct deps: $(echo "$DIRECT_DEPS" | tr '\n' ' ')"

ALL_DEPS="$(
  # shellcheck disable=SC2086
  apt-cache depends --recurse --no-recommends --no-suggests \
    --no-conflicts --no-breaks --no-replaces --no-enhances \
    $DIRECT_DEPS \
  | awk '/^\w/ {print $1}' \
  | sort -u
)"
log "Recursive closure: $(echo "$ALL_DEPS" | wc -l) candidate packages"

log "Running apt-get download into $APT_DEPS_DIR"
(
  cd "$APT_DEPS_DIR"
  echo "$ALL_DEPS" | xargs -n50 apt-get download 2>&1 \
    | grep -vE "Can't select (versions|provides) only candidate|Unable to locate" \
    || true
)
APT_DEB_COUNT="$(find "$APT_DEPS_DIR" -maxdepth 1 -name '*.deb' | wc -l)"
[[ "$APT_DEB_COUNT" -gt 0 ]] || die "apt-get download produced no .debs"
log "Downloaded $APT_DEB_COUNT apt .deb packages (before arch prune)"

# Prune any .deb whose architecture doesn't match the target.  When the
# build host has foreign architectures enabled (``dpkg --print-foreign-
# architectures`` shows ``i386`` etc.), apt-cache depends walks
# Multi-Arch: same/foreign packages and apt-get download fetches both
# variants -- those would be rejected by ``dpkg -i`` on the air-gap host
# with ``package architecture (i386) does not match system (amd64)``.
# Keep ``Architecture: all`` packages (e.g., python3-pip-whl); they're
# arch-independent and always valid.
PRUNED=$(find "$APT_DEPS_DIR" -maxdepth 1 -name '*.deb' \
           ! -name "*_${ARCH}.deb" ! -name "*_all.deb" -print -delete | wc -l)
if [[ "$PRUNED" -gt 0 ]]; then
  log "Pruned $PRUNED non-${ARCH} .deb files from the bundle"
fi
APT_DEB_COUNT="$(find "$APT_DEPS_DIR" -maxdepth 1 -name '*.deb' | wc -l)"
log "Final apt .deb count: $APT_DEB_COUNT"

# ---------------------------------------------------------------------------
# 5. pip download -- the lock's files + pip, hash-pinned
# ---------------------------------------------------------------------------

WHEELS_DIR="$STAGE/wheels"
mkdir -p "$WHEELS_DIR"

log "Fetching the lock's files into $WHEELS_DIR with $PYTHON_BIN (hash-pinned)"
# Exactly the files requirements-lock.txt pins for this Python and platform,
# each held to both its digests (scripts/airgap_pinned_wheels.sh, also used
# by buildAirGapBundle.sh), plus pip's pinned wheel.  The target's postinst
# installs them with --require-hashes, so a wheel compiled here would be
# refused there; a project with no wheel comes as its pinned sdist, with the
# hash-pinned build tools beside it.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
sh "$SCRIPT_DIR/airgap_pinned_wheels.sh" "$PYTHON_BIN" "$LOCK_FILE" "$WHEELS_DIR" "$PIP_LOCK_FILE" \
  >"$STAGE/pip-download.log" 2>&1 \
  || { tail -30 "$STAGE/pip-download.log"; die "the hash-pinned download failed (see the lines above)"; }

WHEEL_COUNT="$(find "$WHEELS_DIR" -maxdepth 1 -type f | wc -l)"
log "Fetched $WHEEL_COUNT files, each checked against requirements-lock.txt"

# ---------------------------------------------------------------------------
# 6. README -- explains the offline install path
# ---------------------------------------------------------------------------

cat > "$STAGE/README.txt" <<EOF
SysManage Agent -- air-gap install bundle
=========================================

Built       : $(date -u +'%Y-%m-%dT%H:%M:%SZ')
Built-on    : Ubuntu ${HOST_RELEASE} / Python $("$PYTHON_BIN" --version 2>&1 | awk '{print $2}')
Target      : Ubuntu ${UBUNTU_RELEASE} / ${ARCH}
Main pkg    : ${DEB_NAME}
apt-deps/   : ${APT_DEB_COUNT} recursive apt dependencies
wheels/     : ${WHEEL_COUNT} Python files (requirements-lock.txt, each hash-checked, + pip)

Install on the air-gapped host
------------------------------

  sudo mount /dev/sr1 /mnt          # or /dev/sr0 -- check 'lsblk -f' for the
                                    # SYSMANAGE-AGENT label
  cd /mnt

  # Single command: dpkg resolves install order from the Depends: graph.
  # The PIP_NO_INDEX + PIP_FIND_LINKS env vars are read by the
  # sysmanage-agent postinst's pip install step (which builds the
  # /opt/sysmanage-agent/.venv) -- without them, pip would try to
  # reach PyPI and fail.
  sudo PIP_NO_INDEX=1 PIP_FIND_LINKS=/mnt/wheels \\
       dpkg -i apt-deps/*.deb ${DEB_NAME}

  # If dpkg complains about a leftover dep problem, this fixes it
  # offline:
  sudo PIP_NO_INDEX=1 PIP_FIND_LINKS=/mnt/wheels dpkg --configure -a

Post-install -- connect the agent to its server
-----------------------------------------------

  sudo cp /etc/sysmanage-agent/sysmanage-agent.yaml.example /etc/sysmanage-agent.yaml
  sudo \$EDITOR /etc/sysmanage-agent.yaml
      # Set: server.hostname (or IP) of the sysmanage server reachable
      #      from this VM (e.g., 10.60.0.1 for the airgap test fabric),
      #      server.port, and any registration key.

  sudo systemctl restart sysmanage-agent
  sudo systemctl status  sysmanage-agent

When you're done:
  cd /
  sudo umount /mnt

If you re-build the bundle later, eject the old ISO from this VM first:
  virsh -c qemu:///system change-media sysmanage-private-agent <target> --eject
EOF

# ---------------------------------------------------------------------------
# 7. Build the ISO
# ---------------------------------------------------------------------------

log "Building ISO with ${ISO_TOOL}"
# Clear any pre-existing output file.  xorriso refuses to overwrite when
# the target exists with restrictive perms (e.g., owned by root from a
# previous sudo'd run), surfacing as "Failed to open device : Permission
# denied".  rm with --force ignores the "doesn't exist" case.
if [[ -e "$ISO_PATH" ]]; then
  # Best-effort remove.  If the file is owned by another user (e.g.,
  # from a prior sudo'd run) we'll fail silently here and the actual
  # error will surface from xorriso below as "Permission denied" --
  # which is clear enough to act on (chown / rm with sudo by hand).
  rm -f "$ISO_PATH" 2>/dev/null || true
fi
case "$ISO_TOOL" in
  xorrisofs)
    "$ISO_TOOL" -quiet -o "$ISO_PATH" -V "$ISO_LABEL" -r -J "$STAGE"
    ;;
  genisoimage|mkisofs)
    "$ISO_TOOL" -o "$ISO_PATH" -V "$ISO_LABEL" -r -J "$STAGE" >/dev/null
    ;;
esac

log "ISO     : $ISO_PATH ($(du -h "$ISO_PATH" | cut -f1))"
log ""
log "Mount on the air-gap agent VM:"
log "  virsh -c qemu:///system domblklist sysmanage-private-agent"
log "  virsh -c qemu:///system change-media sysmanage-private-agent <target> \\"
log "    $ISO_PATH --update --live"
