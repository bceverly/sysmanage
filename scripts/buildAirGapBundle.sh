#!/usr/bin/env bash
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# buildAirGapBundle.sh -- Build a multi-OS air-gap install ISO for the
# sysmanage server or sysmanage-agent.  The resulting ISO contains a
# per-platform install bundle for every supported OS, plus a top-level
# install.sh dispatcher that auto-detects the host OS and runs the
# matching platform installer.
#
# Usage:
#   scripts/buildAirGapBundle.sh server   # for sysmanage server
#   scripts/buildAirGapBundle.sh agent    # for sysmanage-agent
#
# Tunables (env vars):
#   DEST_DIR       Output directory (default: /tmp)
#   STAGING_DIR    Staging dir for the ISO tree (default: mktemp)
#   PLATFORMS      Space-separated list to build (default: all).
#                  Useful for "PLATFORMS='ubuntu-resolute' …" smoke tests.
#   PARALLEL       Run platform builds in parallel (default: 1 = serial).
#                  Set to 4 for 4-way parallel; uses bash background jobs.
#   RELEASE_TAG    Build from this GitHub release (v3.16.1.49) instead of
#                  the latest one.  Either way, when the release has ML-DSA-87
#                  signed checksum lists (SHA512SUMS*.txt), every file taken
#                  from it must be listed there.
#
# Requirements on the build host:
#   * docker (or podman aliased to docker)
#   * xorriso or genisoimage
#   * curl, awk, jq
#   * for the Windows part: osslsigncode (scripts/airgap_authenticode.sh
#     OSSLSIGNCODE_VERSION or newer; scripts/install-osslsigncode.sh installs
#     it) and unzip.  The Authenticode signatures of the Visual C++ runtime
#     and of PostgreSQL's programs and libraries are checked against
#     scripts/airgap-authenticode-roots.pem; a bad or missing one fails the
#     build.
#
# Output:
#   $DEST_DIR/sysmanage-(server|agent)-bundle.iso
#
# Architecture:
#
# The script orchestrates a set of per-platform "builder" functions.
# Each builder:
#   1. Spins up the relevant Docker container (or uses a non-Docker path
#      for Win/macOS/BSD which pull from GitHub Releases).
#   2. Inside the container: downloads the package, its native-package
#      dependency closure, and its Python wheel closure.
#   3. Copies output to $STAGING/<platform-subdir>/.
#   4. Writes a platform-specific install.sh inside that subdir.
#
# When all builders have completed, the dispatcher install.sh is dropped
# at the staging root and the whole tree is wrapped into an ISO.
#
# Each builder function is INTENTIONALLY SELF-CONTAINED so new platforms
# can be added without touching unrelated code.  Stubs are provided for
# platforms that still need their fetch logic written; the dispatcher
# treats a missing subdirectory as "platform not in this bundle" and
# logs a useful error rather than installing the wrong thing.

set -euo pipefail

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

PRODUCT="${1:-}"
case "$PRODUCT" in
  server|agent|proplus) ;;
  *)
    echo "usage: $0 server|agent|proplus" >&2
    exit 2
    ;;
esac

# Map abstract product → concrete package details.
#
# EXTRAS_* are extra top-level package roots fed into the recursive
# dep walk on top of the package's own Depends: field.  The sysmanage
# server bundle needs PostgreSQL server too, but that's declared as a
# Recommends: on the .deb (so it's intentionally omitted from the
# Depends: chain, and the dep walk uses --no-recommends).  Injecting
# it as an explicit root pulls postgresql + its transitive deps into
# the bundle so an air-gapped target can stand up the DB locally.
case "$PRODUCT" in
  server)
    PKG_NAME="sysmanage"
    PPA_NAME="bceverly/sysmanage"
    # Use the runtime-only requirements (no playwright/semgrep/pytest/…),
    # mirroring the agent.  The full requirements.txt drags dev tooling
    # into every bundle and -- critically -- playwright has no musl wheel,
    # which breaks the Alpine build.  Builders fall back to fetching this
    # file from the repo tag if the package doesn't ship it yet.
    REQ_PATH_IN_DEB="./opt/sysmanage/requirements-prod.txt"
    REQ_PATH_IN_RPM="/opt/sysmanage/requirements-prod.txt"
    EXTRAS_DEB="postgresql postgresql-contrib"
    # Installed from the media before the package itself (Debian/Ubuntu).
    INSTALL_FIRST_DEB="postgresql postgresql-contrib"
    EXTRAS_RPM="postgresql-server postgresql-contrib"
    EXTRAS_APK="postgresql postgresql-contrib"
    EXTRA_PPA_NAME=""
    EXTRA_COPR_NAME=""
    ;;
  agent)
    PKG_NAME="sysmanage-agent"
    PPA_NAME="bceverly/sysmanage-agent"
    REQ_PATH_IN_DEB="./opt/sysmanage-agent/requirements-prod.txt"
    REQ_PATH_IN_RPM="/opt/sysmanage-agent/requirements-prod.txt"
    # Backups on an air-gapped site (ROADMAP 25.9): restate and restate-proxy
    # (for a storage host) travel with the agent (no NFS client since 28.10), from
    # restate's own PPA and COPR, so "Equip for backup" installs them from
    # the site's repository rather than the internet.
    EXTRAS_DEB="restate restate-proxy"
    INSTALL_FIRST_DEB=""
    EXTRAS_RPM="restate restate-proxy"
    EXTRAS_APK=""
    EXTRA_PPA_NAME="bceverly/restate"
    EXTRA_COPR_NAME="bceverly/restate"
    ;;
  proplus)
    # The Pro+ overlay doesn't bundle OS packages -- it carries the
    # build host's Cython engine .so files, JS plugin shims, license
    # JWT, and cached public_key.pem.  None of the PKG_NAME / PPA /
    # EXTRAS variables apply; the proplus path short-circuits past
    # the per-platform builders entirely.
    PKG_NAME=""
    PPA_NAME=""
    REQ_PATH_IN_DEB=""
    REQ_PATH_IN_RPM=""
    EXTRAS_DEB=""
    EXTRAS_RPM=""
    EXTRAS_APK=""
    INSTALL_FIRST_DEB=""
    EXTRA_PPA_NAME=""
    EXTRA_COPR_NAME=""
    ;;
esac

DEST_DIR="${DEST_DIR:-/tmp}"
# Stage under /var/tmp, NOT /tmp.  On systemd 256+ (Ubuntu resolute,
# Fedora 40+) /tmp defaults to tmpfs -- i.e. RAM-backed -- so staging the
# multi-GB bundle tree (per-distro package + wheel closures, then the
# assembled ISO image) there fills physical memory and the OOM killer
# takes down whatever has the largest RSS, frequently the sysmanage
# backend that launched the build.  /var/tmp is disk-backed by FHS
# convention and survives across the build, so the staging tree never
# competes with RAM.  Honour an explicit STAGING_DIR / TMPDIR override.
STAGING_DIR="${STAGING_DIR:-$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-bundle-XXXXXX")}"
PARALLEL="${PARALLEL:-1}"
# The releases build-targets.yaml promises (Launchpad: jammy, noble, resolute;
# the Debian apt suite: 12 and 13; Copr: Fedora 44 and 45).
PLATFORMS_ALL="ubuntu-jammy ubuntu-noble ubuntu-resolute debian-bookworm debian-trixie fedora-44 fedora-45 rhel-9 opensuse-leap alpine-3.22 freebsd netbsd openbsd macos windows"
PLATFORMS="${PLATFORMS:-$PLATFORMS_ALL}"
ISO_LABEL="SYSMANAGE-$(echo "$PRODUCT" | tr a-z A-Z)"
ISO_PATH="${DEST_DIR}/sysmanage-${PRODUCT}-bundle.iso"

# Per-platform build logs are preserved here -- OUTSIDE the staging tree
# so they never bloat the ISO -- even when a platform fails and its
# staging subdir is removed.  Without this the only evidence of WHY a
# platform dropped out vanishes with _safe_rmdir, and the bundle
# silently ships missing that platform's dependency closure.
BUNDLE_LOG_DIR="${BUNDLE_LOG_DIR:-${DEST_DIR}/sysmanage-${PRODUCT}-bundle-logs}"
# By default the build FAILS LOUDLY (non-zero exit, no ISO) if any
# requested platform failed, because a partial bundle is missing
# dependency closures and will fail to install offline on the dropped
# platforms.  Set ALLOW_PARTIAL_BUNDLE=1 to intentionally ship a
# subset (e.g. when you only care about a few platforms).
ALLOW_PARTIAL_BUNDLE="${ALLOW_PARTIAL_BUNDLE:-0}"

# Where on the host THIS script lives -- needed to find installer assets
# (the dispatcher install.sh) regardless of the cwd we're invoked from.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Authenticode checks of the Windows files (osslsigncode).
# shellcheck source=scripts/airgap_authenticode.sh
source "$SCRIPT_DIR/airgap_authenticode.sh"
DISPATCHER_SH="${SCRIPT_DIR}/../installer/airgap-bundle/install.sh"
# The hash-pinned Python download (ROADMAP 28.28), mounted read-only into
# every Linux container at /hashpin: scripts/airgap_pinned_wheels.sh and the
# files it reads.  The package's own requirements-lock.txt says what to fetch.
HASHPIN_MOUNTS=(
  -v "${SCRIPT_DIR}/airgap_pinned_wheels.sh:/hashpin/airgap_pinned_wheels.sh:ro"
  -v "${SCRIPT_DIR}/requirements_lock.py:/hashpin/requirements_lock.py:ro"
  -v "${SCRIPT_DIR}/../requirements-lock-build.txt:/hashpin/requirements-lock-build.txt:ro"
  -v "${SCRIPT_DIR}/../requirements-lock-pip.txt:/hashpin/requirements-lock-pip.txt:ro"
)

log()  { printf '\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }

# GitHub's API allows 60 unauthenticated requests an hour per address, and a
# build asked for the same release JSON dozens of times (every platform, every
# container), so building the agent and server media back to back ran out
# midway (HTTP 403, platforms silently left out).  Each URL is fetched once per
# run; GITHUB_TOKEN, when set, raises the limit.  The containers read the
# product's release from /release.json (RELEASE_JSON, below).
GH_API_CACHE="$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-gh-api-XXXXXX")"
trap 'rm -rf "$GH_API_CACHE"' EXIT
_gh_api() {
  local url="$1" f
  local auth=()
  f="$GH_API_CACHE/$(printf '%s' "$url" | sha256sum | cut -c1-32).json"
  if [[ ! -s "$f" ]]; then
    [[ -n "${GITHUB_TOKEN:-}" ]] && auth=(-H "Authorization: Bearer ${GITHUB_TOKEN}")
    curl -fsSL "${auth[@]}" "$url" > "$f.$$" || { rm -f "$f.$$"; return 1; }
    mv "$f.$$" "$f"
  fi
  cat "$f"
}

# The GitHub API URL of the product release the media are built from: the
# latest release, or RELEASE_TAG (v3.16.1.49 or 3.16.1.49) to build from a
# named one -- GitHub's "latest" is only as new as the last release whose
# publish step finished.  $1: owner/repo (default: the product's).
_release_api_url() {
  local repo="${1:-$(_gh_owner_repo)}"
  if [[ -n "${RELEASE_TAG:-}" ]]; then
    echo "https://api.github.com/repos/${repo}/releases/tags/v${RELEASE_TAG#v}"
  else
    echo "https://api.github.com/repos/${repo}/releases/latest"
  fi
}

# What the ISO carries, one line per item and platform, written to
# MANIFEST.txt at the ISO's root (ROADMAP 28.35).  Every ID must be an
# airgap.iso_items id in bundled-components.yaml, and every install-time
# download listed there names the ID that carries it:
# tests/test_airgap_iso_manifest.py compares the two both ways.  Usage:
#   _manifest ID PLATFORM [DETAIL]
_manifest() {
  printf '%s\t%s\t%s\n' "$1" "$2" "${3:-}" >> "$STAGING_DIR/MANIFEST.txt"
}
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }

# Remove a staging subdir that may contain root-owned files left
# behind by Docker (which runs containers as root by default and
# bind-mounted /out is therefore populated as root, not the host
# user).  Plain ``rm -rf`` returns non-zero on those files which --
# under ``set -e`` -- would kill the entire build prematurely.
# Spin up a throwaway container to chown the tree back to us, then
# rm.  Errors are always swallowed: cleanup is best-effort.
_safe_rmdir() {
  local target="$1"
  [[ -e "$target" ]] || return 0
  if ! rm -rf "$target" 2>/dev/null; then
    docker run --rm -v "$target":/work alpine:3.20 \
      sh -c "chown -R $(id -u):$(id -g) /work" >/dev/null 2>&1 || true
    rm -rf "$target" 2>/dev/null || true
  fi
  return 0
}

# Map a platform key to its staging subdir name.  Linux builders stage
# under linux-<platform>; the release-asset builders (bsd/macos/windows)
# stage under <platform> directly.
_outdir_for_platform() {
  case "$1" in
    ubuntu-*|debian-*|fedora-*|rhel-*|opensuse-*|alpine-*) echo "linux-$1" ;;
    *) echo "$1" ;;
  esac
}

# True for the Docker-driven Linux platforms that carry a full
# .deb/.rpm + wheel dependency closure (a failure there = broken
# bundle).  False for the release-asset platforms (bsd/macos/windows).
_is_linux_platform() {
  case "$1" in
    ubuntu-*|debian-*|fedora-*|rhel-*|opensuse-*|alpine-*) return 0 ;;
    *) return 1 ;;
  esac
}

# Failure handler for the Docker-based Linux builders.  Surface the tail
# of the build log, PRESERVE the full log outside the staging tree (so
# it survives the staging-dir cleanup), then drop the incomplete staging
# subdir so it isn't wrapped into the ISO.
_linux_build_failed() {
  local platform="$1" outdir="$2"
  tail -30 "$outdir/build.log" 2>/dev/null || true
  mkdir -p "$BUNDLE_LOG_DIR"
  cp -f "$outdir/build.log" "$BUNDLE_LOG_DIR/${platform}.log" 2>/dev/null || true
  warn "[$platform] docker build failed -- skipping (full log: $BUNDLE_LOG_DIR/${platform}.log)"
  _safe_rmdir "$outdir"
}

# Resource thresholds for the build.  The per-distro Docker builds
# compile wheels (~1 GB each) and stage a multi-GB tree; a starved host
# OOM-kills them and silently ships a hollow ISO.  Mirror the values the
# backend's resource-status preflight uses.  All overridable via env.
MIN_BUILD_AVAIL_MB="${MIN_BUILD_AVAIL_MB:-2048}"   # RAM + free swap floor
SOFT_BUILD_RAM_MB="${SOFT_BUILD_RAM_MB:-1024}"     # real-RAM warn threshold
MIN_BUILD_DISK_GB="${MIN_BUILD_DISK_GB:-5}"        # free-disk floor
SOFT_BUILD_DISK_GB="${SOFT_BUILD_DISK_GB:-10}"     # free-disk warn threshold

# Read a /proc/meminfo field (e.g. MemAvailable, SwapFree) in MB, or -1.
_meminfo_mb() {
  awk -v k="$1:" '$1==k {printf "%d", $2/1024; f=1} END{ if(!f) print -1 }' \
    /proc/meminfo 2>/dev/null
}

# Free whole-GB on the filesystem holding $1, walking up to an existing
# ancestor so a not-yet-created dir doesn't break df.
_disk_free_gb() {
  local p="$1"
  while [[ -n "$p" && ! -e "$p" ]]; do
    [[ "$p" == "/" ]] && break
    p="$(dirname "$p")"
  done
  df -PBG "$p" 2>/dev/null | awk 'NR==2 {gsub("G","",$4); print $4+0}'
}

# Refuse to start a starved build (override: SKIP_RESOURCE_CHECK=1).
preflight_resources() {
  if [[ "${SKIP_RESOURCE_CHECK:-0}" == "1" ]]; then
    warn "resource pre-flight skipped (SKIP_RESOURCE_CHECK=1)"
    return 0
  fi
  [[ -r /proc/meminfo ]] || { warn "no /proc/meminfo -- skipping resource pre-flight"; return 0; }
  local mem_avail swap_free avail disk_dest disk_stage disk_min
  mem_avail="$(_meminfo_mb MemAvailable)"; [[ "$mem_avail" =~ ^[0-9]+$ ]] || mem_avail=0
  swap_free="$(_meminfo_mb SwapFree)";     [[ "$swap_free" =~ ^[0-9]+$ ]] || swap_free=0
  avail=$(( mem_avail + swap_free ))
  disk_dest="$(_disk_free_gb "$DEST_DIR")";              [[ "$disk_dest"  =~ ^[0-9]+$ ]] || disk_dest=0
  disk_stage="$(_disk_free_gb "${STAGING_DIR:-/var/tmp}")"; [[ "$disk_stage" =~ ^[0-9]+$ ]] || disk_stage=0
  disk_min=$(( disk_dest < disk_stage ? disk_dest : disk_stage ))
  log "Resources : RAM avail ${mem_avail}MB + swap free ${swap_free}MB = ${avail}MB ; disk free ${disk_min}GB"

  local fatal=0
  if (( avail < MIN_BUILD_AVAIL_MB )); then
    warn "only ${avail}MB RAM+swap free; need >= ${MIN_BUILD_AVAIL_MB}MB (add swap or grow the VM)"
    fatal=1
  fi
  if (( disk_min < MIN_BUILD_DISK_GB )); then
    warn "only ${disk_min}GB free disk; need >= ${MIN_BUILD_DISK_GB}GB"
    fatal=1
  fi
  if (( fatal )); then
    die "insufficient resources for a bundle build -- free up RAM/disk, or set SKIP_RESOURCE_CHECK=1 to try anyway."
  fi
  (( mem_avail < SOFT_BUILD_RAM_MB )) \
    && warn "only ${mem_avail}MB real RAM free -- the build will lean on swap and run slowly"
  (( disk_min < SOFT_BUILD_DISK_GB )) \
    && warn "only ${disk_min}GB free disk -- a full build can use several GB"
  return 0
}

# ---------------------------------------------------------------------------
# Pre-flight
# ---------------------------------------------------------------------------

for cmd in docker curl jq awk xorrisofs; do
  command -v "$cmd" >/dev/null 2>&1 \
    || die "missing required tool: $cmd
Install with:  sudo apt install xorriso docker.io curl jq"
done

# The Windows part checks the signatures of what it stages: no osslsigncode
# (or an old one), no build.
if [[ " $PLATFORMS " == *" windows "* ]]; then
  authenticode_check_tool || die "osslsigncode is required for the Windows part of the media (see above)."
  command -v unzip >/dev/null 2>&1 \
    || die "missing required tool: unzip (the PostgreSQL zip's signatures are checked).  Install with:  sudo apt install unzip"
fi

docker info >/dev/null 2>&1 \
  || die "docker daemon not reachable.  Start it (sudo systemctl start docker) and add yourself to the docker group (sudo usermod -aG docker \$USER ; re-login)."

[[ -f "$DISPATCHER_SH" ]] \
  || die "dispatcher template not found at $DISPATCHER_SH
Expected the file installer/airgap-bundle/install.sh next to this script."

log "Product   : $PRODUCT  ($PKG_NAME)"
log "PPA       : $PPA_NAME"
log "Staging   : $STAGING_DIR"
log "Output    : $ISO_PATH"
log "Platforms : $PLATFORMS"

# The Pro+ overlay bundle is a lightweight file copy (no Docker, no
# wheel compile), so it doesn't need the resource floor.
[[ "$PRODUCT" == "proplus" ]] || preflight_resources

# Resolve the upstream release version (e.g. "2.4.0.2") from the
# GitHub release tag.  We strip a leading "v" because tags are
# typically vX.Y.Z but the user-facing version is X.Y.Z.  If the
# fetch fails (rate-limited, offline, etc.) we leave the marker
# empty and the API row stays version=null -- non-fatal.
if [[ -n "${BUNDLE_VERSION_FILE:-}" ]]; then
  case "$PRODUCT" in
    server)  _gh_repo="bceverly/sysmanage" ;;
    agent)   _gh_repo="bceverly/sysmanage-agent" ;;
    proplus) _gh_repo="bceverly/sysmanage" ;;  # Pro+ rides server's tag.
  esac
  BUNDLE_VERSION="$(_gh_api "$(_release_api_url "$_gh_repo")" 2>/dev/null \
                    | awk -F\" '/"tag_name":/ {print $4; exit}' \
                    | sed -E 's/^v//')" || true
  if [[ -n "${BUNDLE_VERSION:-}" ]]; then
    printf '%s' "$BUNDLE_VERSION" > "$BUNDLE_VERSION_FILE"
    log "Version   : $BUNDLE_VERSION"
  else
    warn "could not resolve upstream release tag for ${_gh_repo}"
  fi
fi

# ---------------------------------------------------------------------------
# Pro+ overlay bundle -- assembled from the build host's own license
# artifacts (Cython engine .so files, JS plugin shims, license JWT,
# cached public_key.pem).  No Docker, no per-distro builders; the
# overlay is OS-agnostic because the engines are loaded by the
# already-installed sysmanage server's Python interpreter on the
# target.  Bails early if the build host isn't itself Pro+-licensed.
# ---------------------------------------------------------------------------

build_proplus() {
  local sysmanage_yaml="/etc/sysmanage.yaml"
  local modules_src="/var/lib/sysmanage/modules"
  local public_key_src="/var/lib/sysmanage/license/public_key.pem"

  [[ -r "$sysmanage_yaml" ]] \
    || die "cannot read $sysmanage_yaml -- build host must be a sysmanage server"
  [[ -d "$modules_src" ]] \
    || die "modules dir not found at $modules_src -- build host must have Pro+ active"
  [[ -r "$public_key_src" ]] \
    || die "license public key not found at $public_key_src -- build host must have phoned home at least once"

  # Pull the license.key string from the yaml (one-line value or a
  # quoted string).  Use grep+sed rather than a yaml parser so this
  # works in the bare shell environment.
  local license_key
  license_key="$(awk '
    BEGIN { in_license = 0 }
    /^license:/ { in_license = 1; next }
    /^[^[:space:]]/ { in_license = 0 }
    in_license && /^[[:space:]]+key:/ {
      sub(/^[[:space:]]+key:[[:space:]]*/, "")
      gsub(/^"|"$/, "")
      print
      exit
    }
  ' "$sysmanage_yaml")"
  [[ -n "$license_key" ]] \
    || die "license.key not set in $sysmanage_yaml -- build host is not Pro+ licensed"

  log "Staging Pro+ overlay (modules + license + public key)"
  mkdir -p "$STAGING_DIR/modules"
  # The installed engines and plugins only: not the loader's per-build
  # runtime copies, staging leftovers or this host's version floor.
  tar -C "$modules_src" --exclude='./.runtime' --exclude='*.incoming.*' \
    --exclude='*.old.*' --exclude='*.tmp' --exclude='./.engine-floor*' \
    --exclude='./.engine-install.*' -cf - . | tar -C "$STAGING_DIR/modules" -xf -
  cp "$public_key_src" "$STAGING_DIR/public_key.pem"
  printf '%s\n' "$license_key" > "$STAGING_DIR/license.key"
  chmod 600 "$STAGING_DIR/license.key"

  # Embed the collector's manifest-signing PUBLIC key, if this build
  # host is a collector.  The repository server drops it into its
  # trusted-collectors keyring (see install.sh below) so it can verify
  # air-gap media signed by THIS collector -- establishing cross-air-gap
  # trust through the same media the operator already hand-carries,
  # rather than a separate out-of-band key exchange.  Only the PUBLIC
  # key travels; the private signing key never leaves the collector.
  # Optional: a build host that isn't a collector ships no key and the
  # repository operator must add it manually before the first ingest.
  local collector_pub="/var/lib/sysmanage/airgap/collector-ed25519.pub"
  if [[ -r "$collector_pub" ]]; then
    log "Embedding collector signing public key into the bundle keyring"
    mkdir -p "$STAGING_DIR/trusted-collectors"
    # Name by sha256 of the key file so multiple collectors' keys can
    # coexist in one repository keyring without clobbering.  This is a
    # cosmetic filename only -- the repository recomputes the canonical
    # fingerprint internally when matching a signature to a key.
    local fp
    fp="$(sha256sum "$collector_pub" | awk '{print $1}')"
    [[ -n "$fp" ]] || fp="collector"
    cp "$collector_pub" "$STAGING_DIR/trusted-collectors/${fp}.pub"
  else
    warn "no collector signing key at $collector_pub -- bundle ships without a trusted-collector key; the repository operator must add it manually before ingesting media"
  fi

  # Idempotent installer that the air-gap target runs as root.  Uses
  # the already-installed sysmanage venv's PyYAML so we don't need a
  # standalone yaml editor on the target.
  cat > "$STAGING_DIR/install.sh" <<'EOF'
#!/bin/sh
# Pro+ overlay installer for sysmanage.  Idempotent -- safe to re-run.
#
# Prerequisite: the sysmanage server package must already be installed
# (i.e. the OS-level air-gap server bundle ran first).  This script
# copies the bundled Pro+ engine modules, license key, and license
# public key into place, edits /etc/sysmanage.yaml to operate offline,
# and restarts the sysmanage service.

set -eu
cd "$(dirname "$0")"

if [ "$(id -u)" != "0" ]; then
  echo "ERROR: must run as root (try: sudo ./install.sh)" >&2
  exit 1
fi

if [ ! -f /etc/sysmanage.yaml ]; then
  echo "ERROR: /etc/sysmanage.yaml not found.  Install the sysmanage" >&2
  echo "       server bundle first, then re-run this overlay." >&2
  exit 2
fi
if [ ! -x /opt/sysmanage/.venv/bin/python ]; then
  echo "ERROR: /opt/sysmanage/.venv/bin/python not found.  This overlay" >&2
  echo "       requires the sysmanage server to be installed first." >&2
  exit 2
fi

echo "[proplus] Verifying and installing Pro+ engine modules..."
install -d -o sysmanage -g sysmanage -m 0750 /var/lib/sysmanage/modules
# Every engine and plugin goes through the server's own gate, as a download
# would: signature and file hashes, then the downgrade floor (an OLDER
# overlay never replaces newer engines), then an atomic swap.  It also
# records each engine in proplus_module_cache.  A refused engine leaves the
# installed one as it was; the rest still install.
OVERLAY_DIR="$(pwd)"
ENGINES_REFUSED=0
(cd /opt/sysmanage && PYTHONPATH=/opt/sysmanage \
  /opt/sysmanage/.venv/bin/python -m backend.licensing.engine_install \
  "$OVERLAY_DIR/modules") || ENGINES_REFUSED=1
chown -R sysmanage:sysmanage /var/lib/sysmanage/modules

echo "[proplus] Installing license public key..."
install -d -o sysmanage -g sysmanage -m 0750 /var/lib/sysmanage/license
install -o sysmanage -g sysmanage -m 0644 public_key.pem \
  /var/lib/sysmanage/license/public_key.pem

# Trusted-collector keyring: if the build host embedded a collector's
# manifest-signing public key, drop it into the repository's keyring so
# the ingestion orchestrator can verify air-gap media signed by that
# collector.  Additive -- never clears existing trusted keys, so an
# overlay re-run or a second collector's bundle just adds another key.
if [ -d trusted-collectors ]; then
  echo "[proplus] Installing trusted-collector keyring..."
  install -d -o sysmanage -g sysmanage -m 0750 \
    /var/lib/sysmanage/airgap/trusted-collectors
  for k in trusted-collectors/*.pub; do
    [ -e "$k" ] || continue
    install -o sysmanage -g sysmanage -m 0644 "$k" \
      /var/lib/sysmanage/airgap/trusted-collectors/
    echo "[proplus]   + $(basename "$k")"
  done
fi

echo "[proplus] Updating /etc/sysmanage.yaml for offline operation..."
LICENSE_KEY="$(cat license.key)"
/opt/sysmanage/.venv/bin/python - "$LICENSE_KEY" <<'PYEOF'
import sys
import yaml
from pathlib import Path

key = sys.argv[1].strip()
path = Path("/etc/sysmanage.yaml")
data = yaml.safe_load(path.read_text()) or {}

lic = data.setdefault("license", {})
lic["key"] = key
# Deliberately do NOT blank phone_home_url here.  The JWT's
# offline_days grace window is the vendor's enforcement lever
# against ISO sharing: an air-gapped target will fail phone-home,
# fall back to the local validator + cached public_key.pem, and
# stay Pro+-active for offline_days (~30) from the last successful
# phone-home.  Operators must refresh this overlay before the grace
# expires.  If we silenced phone_home_url, every shared copy of
# this ISO would run Pro+ until the JWT's exp date -- months or
# years -- with no revocation path.

geo = data.setdefault("geo_lookup", {})
geo["enabled"] = False
geo["ipapi_fallback_enabled"] = False

path.write_text(yaml.safe_dump(data, sort_keys=False))
print("[proplus] /etc/sysmanage.yaml updated")
PYEOF


echo "[proplus] Restarting sysmanage service..."
systemctl restart sysmanage

echo
if [ "$ENGINES_REFUSED" -ne 0 ]; then
  echo "WARNING: some engines or plugins were REFUSED (listed above): they" >&2
  echo "         failed signature verification or are older than the ones" >&2
  echo "         this server already runs.  The installed ones were kept." >&2
fi
echo "Pro+ overlay installed.  Verify with:"
echo "  systemctl status sysmanage"
echo "  curl -ks -H 'Authorization: Bearer <an API key>' https://localhost:8443/api/v1/server-info | python3 -m json.tool"
echo "The 'license_tier' field should now be 'professional' or 'enterprise'."
echo "(Without a token the server answers with the product name only.)"
EOF
  chmod +x "$STAGING_DIR/install.sh"

  cat > "$STAGING_DIR/README.txt" <<EOF
SysManage Pro+ overlay bundle
==============================

Built  : $(date -u +'%Y-%m-%dT%H:%M:%SZ')
Source : $(hostname -f 2>/dev/null || hostname)

This ISO carries the Pro+ engine modules, license JWT, and license
public key from a sysmanage server with an active Pro+ license, ready
to drop onto an air-gapped sysmanage server that has the standard
sysmanage server bundle already installed.

Install on the air-gapped server:

  sudo mount -o loop sysmanage-proplus-bundle.iso /mnt
  sudo /mnt/install.sh
  sudo umount /mnt

The installer is idempotent: re-running it overwrites the modules,
the license key, and the relevant /etc/sysmanage.yaml fields.

Layout:

  install.sh         offline installer (run as root)
  README.txt         this file
  modules/           Cython engine .so files + JS plugin shims
  public_key.pem     ECDSA P-521 public key for license verification
  license.key        license JWT (single line, 0600 perms)
EOF

  log "Building ISO with xorrisofs"
  rm -f "$ISO_PATH" 2>/dev/null || true
  xorrisofs -quiet -o "$ISO_PATH" -V "$ISO_LABEL" -r -J "$STAGING_DIR"
  log "Done."
  log "ISO : $ISO_PATH ($(du -h "$ISO_PATH" | cut -f1))"
}

# Branch off here when building the Pro+ overlay -- no per-platform
# orchestration, no dispatcher install.sh.  build_proplus mints the
# ISO itself and we exit clean.
if [[ "$PRODUCT" == "proplus" ]]; then
  build_proplus
  exit 0
fi

# ---------------------------------------------------------------------------
# Per-platform builders
# ---------------------------------------------------------------------------
#
# Each builder writes its output under $STAGING_DIR/<subdir>/ and creates
# a `install.sh` in that subdir.  The dispatcher will hand off to that
# install.sh after detecting the host OS.
#
# All builders take a single argument: the platform key (e.g.
# "ubuntu-resolute").  This redundancy lets the orchestrator dispatch
# generically.

# Shared: write a Ubuntu/Debian-style per-platform installer that does
# the same env-var-driven offline install we proved out with buildServerIso.sh.
_write_deb_installer() {
  local outdir="$1"
  cat > "$outdir/install.sh" <<EOF
#!/bin/sh
# Per-platform Ubuntu/Debian installer for ${PKG_NAME}.
set -eu
cd "\$(dirname "\$0")"

# Root already (OpenBSD and Alpine have no sudo by default), else sudo.
SUDO=sudo; [ "\$(id -u)" = 0 ] && SUDO=
if ! command -v dpkg >/dev/null 2>&1; then
  echo "ERROR: dpkg not found -- this subdirectory is for Ubuntu/Debian only." >&2
  exit 2
fi

# The main package is the only .deb at this directory's top level;
# dependency .debs live under apt-deps/.
MAIN_DEB="\$(ls -1 *.deb 2>/dev/null | head -1)"
if [ -z "\$MAIN_DEB" ]; then
  echo "ERROR: no .deb found in \$(pwd)" >&2
  exit 3
fi

# apt-deps/ may be empty (e.g. a build host where the dep walk
# produced nothing) -- don't let the literal "apt-deps/*.deb" reach
# dpkg or it'll error before installing anything.
DEP_COUNT=\$(ls -1 apt-deps/*.deb 2>/dev/null | wc -l)
# The media is a flat apt repository (Packages, written by the builder): apt
# installs from it and nothing else, choosing among alternatives and ordering
# the configuration as an online install does.  A plain dpkg -i of every file
# installed alternatives that conflict with the system (libelogind0 against
# libsystemd0 on Debian 12) and configured nginx again after SysManage had
# pointed it at a certificate not yet in place, leaving both half-installed
# (2026-12-22).  Media without Packages (older builds) keep the dpkg path.
if [ -f Packages ] && command -v apt-get >/dev/null 2>&1; then
  LIST="\$(mktemp)"
  echo "deb [trusted=yes] file:\$(pwd) ./" > "\$LIST"
  chmod 644 "\$LIST"
  APT="apt-get -o Dir::Etc::SourceList=\$LIST -o Dir::Etc::SourceParts=/dev/null -o APT::Get::List-Cleanup=0"
  \$SUDO \$APT update
  MAIN_PKG="\$(dpkg-deb -f "\$MAIN_DEB" Package)"
  # What the product needs in place before its own postinst runs (the server:
  # PostgreSQL, and OpenBAO, which the postinst would otherwise download).
  FIRST="${INSTALL_FIRST_DEB}"
  [ -f apt-deps/openbao_amd64.deb ] && FIRST="\$FIRST openbao"
  run_apt() {
    \$SUDO env DEBIAN_FRONTEND=noninteractive PIP_NO_INDEX=1 \\
         PIP_FIND_LINKS="\$(pwd)/wheels" SYSMANAGE_PYTHON_BUNDLE="\$(pwd)/python" \\
         \$APT install -y --no-install-recommends "\$@"
  }
  RC=0
  # shellcheck disable=SC2086
  case "\$FIRST" in *[!\ ]*) run_apt \$FIRST || RC=\$? ;; esac
  [ "\$RC" -eq 0 ] && { run_apt "\$MAIN_PKG" || RC=\$?; }
  rm -f "\$LIST"
  exit "\$RC"
fi

echo "Installing \$MAIN_DEB + \$DEP_COUNT deps..."
install_all() {
  if [ "\$DEP_COUNT" -gt 0 ]; then
    \$SUDO env PIP_NO_INDEX=1 PIP_FIND_LINKS="\$(pwd)/wheels" \\
         SYSMANAGE_PYTHON_BUNDLE="\$(pwd)/python" \\
         dpkg -i apt-deps/*.deb "\$MAIN_DEB"
  else
    \$SUDO env PIP_NO_INDEX=1 PIP_FIND_LINKS="\$(pwd)/wheels" \\
         SYSMANAGE_PYTHON_BUNDLE="\$(pwd)/python" \\
         dpkg -i "\$MAIN_DEB"
  fi
}
# One dpkg pass installs in name order, so a package that PRE-depends on a
# newer library later in the list is refused ("pre-dependency problem":
# systemd before libsystemd-shared, the 26.04 server media, 2026-11-14).
# The first pass configures that library; a second pass installs the rest.
if ! install_all; then
  echo "Some packages waited for others; installing again..."
  install_all
fi
\$SUDO dpkg --configure -a
EOF
  chmod +x "$outdir/install.sh"
}

# Shared: Fedora/RHEL/openSUSE installer.
_write_rpm_installer() {
  local outdir="$1"
  local tool="$2"   # dnf | yum | zypper
  local install
  # dnf: rpm-deps/ is a repository (the builder ran createrepo_c), so dnf
  # takes from it only what this host lacks, with the host's own online
  # repositories left out.  Handing dnf every file instead asked it to
  # install the whole closure at the builder's versions, which it refused
  # ("would result in removing the following protected packages: dnf").
  # zypper (no --allowerasing; --no-remote leaves out every remote repo)
  # still takes the files.
  # shellcheck disable=SC2016  # $OFFLINE and $MAIN_RPM belong to install.sh
  case "$tool" in
    zypper)
      install='zypper --non-interactive $OFFLINE install --allow-unsigned-rpm rpm-deps/*.rpm "$MAIN_RPM"' ;;
    *)
      install="${tool}"' install -y --allowerasing $OFFLINE --nogpgcheck "./$MAIN_RPM"' ;;
  esac
  cat > "$outdir/install.sh" <<EOF
#!/bin/sh
# Per-platform ${tool} installer for ${PKG_NAME}.
set -eu
cd "\$(dirname "\$0")"

# Root already (OpenBSD and Alpine have no sudo by default), else sudo.
SUDO=sudo; [ "\$(id -u)" = 0 ] && SUDO=
if ! command -v ${tool} >/dev/null 2>&1; then
  echo "ERROR: ${tool} not found -- this subdirectory is for ${tool}-based systems." >&2
  exit 2
fi

MAIN_RPM="\$(ls -1 *.rpm 2>/dev/null | head -1)"
if [ -z "\$MAIN_RPM" ]; then
  echo "ERROR: no .rpm found in \$(pwd)" >&2
  exit 3
fi

DEP_COUNT=\$(ls -1 rpm-deps/*.rpm 2>/dev/null | wc -l)
# Offline: the media carry the whole dependency closure, so the host's own
# repositories are left out (an air-gapped host cannot reach them, and an
# unreachable repository makes ${tool} fail before installing anything).
# MEDIA_USE_HOST_REPOS=1 keeps them, for a host with a local mirror.
if [ "${tool}" = zypper ]; then
  OFFLINE=--no-remote
  [ "\$DEP_COUNT" -gt 0 ] || { echo "ERROR: rpm-deps/ is empty" >&2; exit 3; }
elif [ -f rpm-deps/repodata/repomd.xml ]; then
  OFFLINE="--disablerepo=* --repofrompath=sysmanage-media,\$(pwd)/rpm-deps --enablerepo=sysmanage-media"
else
  OFFLINE="--disablerepo=*"
fi
[ "\${MEDIA_USE_HOST_REPOS:-0}" = 1 ] && OFFLINE="\${OFFLINE#--disablerepo=\* }"
echo "Installing \$MAIN_RPM + \$DEP_COUNT deps..."
# \$OFFLINE is split on purpose; no file name starts with "--disablerepo=".
exec \$SUDO env PIP_NO_INDEX=1 PIP_FIND_LINKS="\$(pwd)/wheels" ${install}
EOF
  chmod +x "$outdir/install.sh"
}

# ----- OpenBAO artifact staging (air-gap secrets broker) -------------------
#
# OpenBAO is central to SysManage and must be present for an offline install.
# `bao` is a single static binary with no dependency tree, so staging it is
# trivial: for deb/rpm platforms we drop the native package into the same
# dep dir the per-platform install.sh already batch-installs (so OpenBAO is
# installed offline "for free"); for the others we stage the extracted
# binary under <subdir>/openbao/bao, which the platform install.sh drops at
# /usr/local/bin/bao before installing the OS package.  Runs on the HOST
# after the container build (curl + jq are host requirements).
_OPENBAO_REPO="openbao/openbao"
# Phase 13.1.H: pin the staged OpenBAO to a specific release so air-gap bundles
# are REPRODUCIBLE -- a bundle built today and one built next month embed the same
# bao. Matches the version pinned by the online installers (installer/macos/
# postinstall.sh). Override with OPENBAO_VERSION=x.y.z for a custom build.
_OPENBAO_VERSION="${OPENBAO_VERSION:-2.5.4}"

_openbao_asset_url() {
  # $1 = jq regex matched against asset .name.  Resolves against the PINNED
  # release tag (not "latest"), so the staged artifact is deterministic.
  _gh_api \
    "https://api.github.com/repos/${_OPENBAO_REPO}/releases/tags/v${_OPENBAO_VERSION}" \
    2>/dev/null \
    | jq -r ".assets[] | select(.name | test(\"$1\")) | .browser_download_url" \
    | head -1
}

# Put a downloaded file into a builder's output folder.  The Docker builders
# leave their folders owned by root, so a plain write there failed ("curl:
# (23) ... ERROR on write") and the server's media went out with no OpenBAO
# (lab, 2026-11-14): copy it in through a container when the folder is not
# ours.
_place_file() {
  local src="$1" dest="$2"
  mkdir -p "$(dirname "$dest")" 2>/dev/null || true
  install -m 0644 "$src" "$dest" 2>/dev/null && return 0
  docker run --rm -v "$(dirname "$dest")":/work -v "$src":/src:ro alpine:3.20 \
    sh -c "cp /src '/work/$(basename "$dest")' && chmod 0644 '/work/$(basename "$dest")'" \
    >/dev/null 2>&1
}

# OpenBAO is required on a server's media: without it the offline install has
# no secrets broker.  A server bundle that cannot stage it stops here, unless
# ALLOW_PARTIAL_BUNDLE=1 says a partial bundle is wanted.
_openbao_missing() {
  if [[ "$PRODUCT" == "server" && "$ALLOW_PARTIAL_BUNDLE" != "1" ]]; then
    die "[openbao] $1 -- a server bundle needs OpenBAO (ALLOW_PARTIAL_BUNDLE=1 to ship without it)"
  fi
  warn "[openbao] $1"
}

# The SHA-256 installer/openbao/bao-sha256.txt pins for an OpenBAO release
# file, and our own SHA-512 of the same bytes in bao-sha512.txt (ROADMAP
# 28.28; upstream publishes SHA-256 only).  Empty when the file has no line
# for it, e.g. a custom OPENBAO_VERSION.  A download is refused when it does
# not match either.
_BAO_PINS="${SCRIPT_DIR}/../installer/openbao/bao-sha256.txt"
_BAO_PINS_512="${SCRIPT_DIR}/../installer/openbao/bao-sha512.txt"
_bao_pinned_sha() {
  awk -v f="$1" '$2 == f { print $1; exit }' "${2:-$_BAO_PINS}" 2>/dev/null
}

# An OpenBAO release file ($1 its URL, $2 the download, $3 its name) with no
# pin here (a custom OPENBAO_VERSION): 0 when upstream's checksums-<os>.txt
# beside it in the same release lists it with the same SHA-256.
_bao_upstream_check() {
  local url="$1" file="$2" name="$3" os want
  os=$(sed -E 's/^(bao|openbao)(-hsm)?_[^_]+_([A-Za-z]+)_.*/\3/' <<<"$name" | tr '[:upper:]' '[:lower:]')
  want=$(curl -fsSL "${url%/*}/checksums-${os}.txt" 2>/dev/null \
         | awk -v f="$name" '$2 == f { print $1; exit }') || want=""
  if [ -z "$want" ]; then
    warn "[openbao] $name: no pin here and no entry in upstream's checksums-${os}.txt -- refused"
    return 1
  fi
  if [ "$(sha256sum "$file" | cut -d' ' -f1)" != "$want" ]; then
    warn "[openbao] $name does not match upstream's checksums-${os}.txt -- refused"
    return 1
  fi
  warn "[openbao] $name: OPENBAO_VERSION=${_OPENBAO_VERSION} has no pins here; checked against upstream's SHA-256 only (pin it in installer/openbao/ for SHA-512)"
  return 0
}

# Download an OpenBAO release file to $2 and hold it to its pinned SHA-256
# and SHA-512.
_bao_download() {
  local url="$1" dest="$2" name want want512 got
  name="$(basename "$url")"
  curl -fsSL -o "$dest" "$url" || return 1
  want="$(_bao_pinned_sha "$name")"
  want512="$(_bao_pinned_sha "$name" "$_BAO_PINS_512")"
  if [ -z "$want" ]; then
    # A custom OPENBAO_VERSION has no pins: hold it to upstream's own
    # checksums-<os>.txt of that release (SHA-256 only), never to nothing.
    _bao_upstream_check "$url" "$dest" "$name" && return 0
    rm -f "$dest"
    return 1
  fi
  got="$(sha256sum "$dest" | cut -d' ' -f1)"
  if [ "$got" != "$want" ]; then
    warn "[openbao] $name does not match its pinned SHA-256 -- refused"
    rm -f "$dest"
    return 1
  fi
  if [ -z "$want512" ] || [ "$(sha512sum "$dest" | cut -d' ' -f1)" != "$want512" ]; then
    warn "[openbao] $name does not match its pinned SHA-512 (installer/openbao/bao-sha512.txt) -- refused"
    rm -f "$dest"
    return 1
  fi
}

# MANIFEST.txt's platform for an output folder (linux-debian-trixie ->
# debian-trixie), as the other items name it.
_platform_of() { local b; b="$(basename "$1")"; echo "${b#linux-}"; }

# One OpenBAO binary: $1 outdir, $2 asset token (Linux_x86_64), $3 ext
# regex, $4 binary name, $5 subfolder under openbao/ ("" = openbao/ itself).
_stage_openbao_binary() {
  local outdir="$1" tok="$2" ext="$3" bin="$4" sub="$5"
  local url; url=$(_openbao_asset_url "_${tok}\\\\.${ext}\$")
  if [ -z "$url" ]; then warn "[openbao] no $tok asset found"; return; fi
  local dir="$outdir/openbao${sub:+/$sub}"
  mkdir -p "$dir"
  local tmp; tmp="$(mktemp)"
  if _bao_download "$url" "$tmp"; then
    if [ "$ext" = "zip" ]; then
      (cd "$dir" && unzip -o "$tmp" "$bin" >/dev/null 2>&1) || true
    else
      tar -xzf "$tmp" -C "$dir" "$bin" 2>/dev/null || true
    fi
    if [ -f "$dir/$bin" ]; then
      log "[openbao] staged $tok into $(basename "$outdir")/openbao${sub:+/$sub}"
      _manifest openbao "$(_platform_of "$outdir")" "openbao${sub:+/$sub}/$bin ($tok)"
    else
      warn "[openbao] could not extract $bin for $tok"
    fi
  fi
  rm -f "$tmp"
}

_stage_openbao() {
  local outdir="$1" kind="$2"
  # The server's secrets broker; the agent never runs it, so its media leave
  # it out (it was installed, unused, on every agent host).
  [[ "$PRODUCT" == "server" ]] || return 0
  case "$kind" in
    deb|rpm)
      # The plain package: OpenBAO also publishes openbao-hsm_*, which the
      # old pattern ("amd64\.deb$") picked first; and its RPMs are named
      # _linux_amd64.rpm, which the old "x86_64\.rpm$" never matched.
      local url; url=$(_openbao_asset_url "^openbao_[0-9.]+_linux_amd64\\\\.${kind}\$")
      [ -n "$url" ] || { _openbao_missing "no .$kind asset found"; return; }
      local tmp; tmp="$(mktemp)"
      local dest="$outdir/${kind}-deps/openbao_amd64.$kind"
      [[ "$kind" == "deb" ]] && dest="$outdir/apt-deps/openbao_amd64.deb"
      [[ "$kind" == "rpm" ]] && dest="$outdir/rpm-deps/openbao_x86_64.rpm"
      if _bao_download "$url" "$tmp" && _place_file "$tmp" "$dest"; then
        log "[openbao] staged .$kind into $(basename "$outdir")/$(basename "$(dirname "$dest")")"
        _manifest openbao "$(_platform_of "$outdir")" "$(basename "$(dirname "$dest")")/$(basename "$dest")"
      else
        _openbao_missing ".$kind download or copy failed for $(basename "$outdir")"
      fi
      rm -f "$tmp"
      ;;
    # Each processor the platform's packages are built for and OpenBAO
    # publishes (no BSD riscv64 / powerpc64le builds exist upstream): the
    # first in openbao/, the others in openbao/<processor>/.
    binary-linux)
      _stage_openbao_binary "$outdir" Linux_x86_64 "tar\\\\.gz" bao ""
      _stage_openbao_binary "$outdir" Linux_arm64 "tar\\\\.gz" bao arm64 ;;
    binary-freebsd|binary-netbsd|binary-openbsd)
      local os="${kind#binary-}"
      os="$(printf '%s' "${os:0:1}" | tr a-z A-Z)${os:1}"
      _stage_openbao_binary "$outdir" "${os}_x86_64" "tar\\\\.gz" bao ""
      _stage_openbao_binary "$outdir" "${os}_arm64" "tar\\\\.gz" bao arm64 ;;
    binary-darwin)
      _stage_openbao_binary "$outdir" Darwin_arm64 "tar\\\\.gz" bao ""
      _stage_openbao_binary "$outdir" Darwin_x86_64 "tar\\\\.gz" bao x86_64 ;;
    binary-windows)
      _stage_openbao_binary "$outdir" Windows_x86_64 zip bao.exe ""
      _stage_openbao_binary "$outdir" Windows_arm64 zip bao.exe arm64 ;;
    *) warn "[openbao] unknown stage kind: $kind" ;;
  esac
}

# ----- Ubuntu / Debian builders (apt-based) --------------------------------

# Ubuntu release codename → Python version + Docker image.
_ubuntu_python_version() {
  case "$1" in
    jammy)    echo "3.10" ;;
    noble)    echo "3.12" ;;
    questing) echo "3.13" ;;
    resolute) echo "3.14" ;;
    *)        echo "" ;;
  esac
}

_ubuntu_image() {
  case "$1" in
    jammy)    echo "ubuntu:22.04" ;;
    noble)    echo "ubuntu:24.04" ;;
    questing) echo "ubuntu:25.10" ;;
    resolute) echo "ubuntu:26.04" ;;
    *)        echo "" ;;
  esac
}

build_ubuntu_like() {
  local platform="$1"           # e.g. ubuntu-resolute
  local codename="${platform#ubuntu-}"
  local image; image=$(_ubuntu_image "$codename")
  local py;    py=$(_ubuntu_python_version "$codename")
  [[ -n "$image" && -n "$py" ]] || die "unknown ubuntu codename: $codename"

  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"
  # Before the container: the repository index it writes must list OpenBAO.
  _stage_openbao "$outdir" deb

  log "[$platform] docker run $image to fetch packages + wheels"
  docker run --rm \
    "${HASHPIN_MOUNTS[@]}" \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e PPA="$PPA_NAME" \
    -e EXTRA_PPA="$EXTRA_PPA_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH="$REQ_PATH_IN_DEB" \
    -e PY="$py" \
    -e EXTRAS="$EXTRAS_DEB" \
    "$image" bash -euxc '
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y --no-install-recommends \
        ca-certificates curl jq gnupg software-properties-common dpkg-dev \
        python3 python3-pip python3-venv \
        gcc libffi-dev libssl-dev libpq-dev python3-dev
      add-apt-repository -y "ppa:${PPA}"
      # The agent also carries restate (25.9): its own PPA.
      if [ -n "$EXTRA_PPA" ]; then add-apt-repository -y "ppa:${EXTRA_PPA}"; fi
      apt-get update -qq

      cd /out
      mkdir -p apt-deps wheels

      # Main package -- try PPA first, fall back to GitHub Releases.
      # The PPA path fails when Launchpad has not yet built (or has
      # failed to build) the binary for this codename, even though
      # the source upload succeeded.  GitHub Releases ships a generic
      # .deb that is binary-compatible with both Debian and Ubuntu
      # (same glibc family, Architecture: all package), so it serves
      # as a resilient fallback.
      if ! apt-get download "$PKG" 2>/dev/null; then
        echo "[$PKG] PPA download failed for ${PPA} -- falling back to GitHub Releases ($REPO)"
        ASSET_URL=$(cat /release.json \
                    | jq -r --arg re "^${PKG}_[0-9][^_]*_(all|amd64)[.]deb$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                    | head -1)
        [ -n "$ASSET_URL" ] || { echo "no .deb in releases for $REPO" >&2; exit 1; }
        # Save under the same _<version>_<arch>.deb glob pattern that
        # apt-get download produces, so downstream globs (`"$PKG"_*.deb`)
        # still match.  The exact version string in the filename does
        # not matter to dpkg-deb invocations below.
        curl -fsSL -o "${PKG}_releases_all.deb" "$ASSET_URL"
        sh /release-check/airgap_release_check.sh "${PKG}_releases_all.deb" "$ASSET_URL"
      fi

      # sysmanage-agent-python (ROADMAP 28.35): the generic agent .deb depends
      # on it where this release has an OpenSSL older than 3.5.  Take it from the
      # same release when this release needs it (it then installs with the
      # rest of apt-deps/).
      MAIN_DEB="$(ls "$PKG"_*.deb "$PKG".deb 2>/dev/null | head -1)"
      if dpkg-deb -f "$MAIN_DEB" Depends | grep -q sysmanage-agent-python; then
        SSLV=$(apt-cache show --no-all-versions libssl3t64 libssl3 2>/dev/null | awk "/^Version:/ {print \$2; exit}")
        if [ -z "$SSLV" ] || dpkg --compare-versions "$SSLV" lt 3.5; then
          PYURL=$(cat /release.json \
                  | jq -r --arg re "^sysmanage-agent-python_[0-9][^_]*_amd64[.]deb$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                  | head -1)
          [ -n "$PYURL" ] || { echo "OpenSSL $SSLV needs sysmanage-agent-python, and the release has none for amd64" >&2; exit 1; }
          curl -fsSL -o apt-deps/sysmanage-agent-python_amd64.deb "$PYURL"
          sh /release-check/airgap_release_check.sh apt-deps/sysmanage-agent-python_amd64.deb "$PYURL"
        fi
      fi

      # Recursive apt deps (filtered to amd64/all).  Note the
      # triple-backslash on \\\${  -- we want the inner bash to see
      # \${ as four literal chars (one backslash + dollar + brace)
      # so grep gets the regex ^\${ to filter Debian-style unresolved
      # template deps like ${PYTHON3}.  A single \\ would make the
      # inner bash try to expand ${...} and choke on the missing }.
      DIRECT="$(dpkg-deb -f "$PKG"_*.deb Depends | tr "," "\n" \
                | awk "{print \$1}" | grep -v "^\\\${" | grep -vE "^$" | sort -u)"
      # Inject product-specific extras (e.g. postgresql for the
      # server) as additional dep-walk roots.  Set by the PRODUCT
      # case at the top of the outer script; agent passes empty.
      ROOTS="$DIRECT $EXTRAS"
      cd apt-deps
      # Expand the dep tree, then filter out two kinds of entries
      # that would poison a batched apt-get download: virtual
      # provides (printed as <name> in angle brackets) and
      # arch-suffixed names like python3:i386 that have no archive
      # entry on amd64.  Then download per-package so one missing
      # entry does not abort the whole batch under xargs.
      DEP_PKGS="$(apt-cache depends --recurse --no-recommends --no-suggests \
                                    --no-conflicts --no-breaks --no-replaces --no-enhances \
                                    $ROOTS \
                  | awk "/^[A-Za-z0-9]/ {print \$1}" \
                  | grep -v "<.*>" \
                  | grep -v ":" \
                  | sort -u)"
      echo "Resolved $(echo "$DEP_PKGS" | wc -l) candidate dep packages"
      _ok=0; _fail=0
      while IFS= read -r _pkg; do
        [ -z "$_pkg" ] && continue
        if apt-get download "$_pkg" >/dev/null 2>&1; then
          _ok=$((_ok+1))
        else
          _fail=$((_fail+1))
        fi
      done <<<"$DEP_PKGS"
      echo "downloaded $_ok apt deps; $_fail were unavailable/virtual"
      find . -maxdepth 1 -name "*.deb" ! -name "*_amd64.deb" ! -name "*_all.deb" -delete
      # Drop legacy "X" packages when a "X-stable" replacement is
      # also bundled.  Ubuntu 26.04 (resolute) introduced runc-stable
      # as the Conflicts: replacement for runc; apt-cache depends
      # --recurse follows both branches and downloads both.  Without
      # this filter, dpkg -i fails on the second of the pair.
      for _stable in $(ls *-stable_*.deb 2>/dev/null); do
        _legacy="${_stable%%-stable_*}"
        rm -f "${_legacy}"_*.deb 2>/dev/null || true
      done
      cd ..

      # The lock the package carries -> the Python files, hash-pinned (below).
      # Build the wheels with the Python the package postinst will use.  The
      # server package carries a helper that picks it: the system python3
      # where it is 3.11+, else a pinned, sha256-verified Python (Ubuntu
      # 22.04 ships 3.10).  --keep-archive puts that archive in the bundle,
      # where the install script points the postinst at it.  The agent
      # package has no helper and keeps the system python3.
      BUILD_PY=python3
      HELPER=usr/share/sysmanage/python/install-python-linux.sh
      if dpkg-deb --fsys-tarfile "$PKG"_*.deb | tar -xO "./$HELPER" > /tmp/pyhelper.sh 2>/dev/null \
         && [ -s /tmp/pyhelper.sh ]; then
        BUILD_PY="$(sh /tmp/pyhelper.sh --prefix /tmp/py --keep-archive /out/python)"
      fi
      # The pinned build records clang and llvm-ar; build with gcc and ar.
      export CC=gcc CXX=g++ AR=ar
      # A package with requirements-lock.txt installs exactly those files,
      # each held to its hash (ROADMAP 28.28): carry those, not a fresh
      # resolution of requirements-prod.txt, whose newer versions and locally
      # built wheels the lock refuses (the offline install then failed).
      # A package without the lock is refused (airgap_pinned_wheels.sh).
      LOCK=/tmp/requirements-lock.txt
      PIPLOCK=/tmp/requirements-lock-pip.txt
      dpkg-deb --fsys-tarfile "$MAIN_DEB" | tar -xO "$(dirname "$REQ_PATH")/requirements-lock.txt" > "$LOCK" 2>/dev/null || true
      dpkg-deb --fsys-tarfile "$MAIN_DEB" | tar -xO "$(dirname "$REQ_PATH")/requirements-lock-pip.txt" > "$PIPLOCK" 2>/dev/null || true
      LOCK_OPTIONAL=$([ "$PKG" = sysmanage-agent ] && echo 1 || echo 0) \
        sh /hashpin/airgap_pinned_wheels.sh "$BUILD_PY" "$LOCK" wheels "$PIPLOCK"
      # A flat apt repository over every .deb on the media (the package,
      # apt-deps/, restate/, sysmanage-nginx/): install.sh lets apt choose
      # from it, as an online install would.
      cd /out && dpkg-scanpackages --multiversion . /dev/null > Packages
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  _write_deb_installer "$outdir"
  log "[$platform] done -- $(find "$outdir/apt-deps" -name '*.deb' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# Distro→image mapping for Debian.  We pull the .deb directly from
# GitHub Releases (no Debian apt source exists in the project) and
# resolve the apt dep closure using Debian's own package metadata.
_debian_image() {
  case "$1" in
    bookworm) echo "debian:12" ;;
    trixie)   echo "debian:13" ;;
    *)        echo "" ;;
  esac
}

build_debian_like() {
  local platform="$1"           # e.g. debian-bookworm
  local codename="${platform#debian-}"
  local image; image=$(_debian_image "$codename")
  [[ -n "$image" ]] || { warn "[$platform] unknown debian codename -- skipping"; return; }

  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"
  # Before the container: the repository index it writes must list OpenBAO.
  _stage_openbao "$outdir" deb

  log "[$platform] docker run $image to fetch .deb + apt deps + wheels"
  docker run --rm \
    "${HASHPIN_MOUNTS[@]}" \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH="$REQ_PATH_IN_DEB" \
    -e EXTRAS="$EXTRAS_DEB" \
    "$image" bash -euxc '
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get install -y --no-install-recommends \
        ca-certificates curl jq gnupg dpkg-dev \
        python3 python3-pip python3-venv python3-dev \
        gcc libffi-dev libssl-dev libpq-dev

      cd /out
      mkdir -p apt-deps wheels

      # Pull the .deb from GitHub Releases.  Asset name pattern is the
      # standard one produced by the build-ubuntu job (which the .deb
      # is binary-compatible with on Debian for the architectures we
      # ship -- both Debian and Ubuntu use the same glibc family).
      ASSET_URL=$(cat /release.json \
                  | jq -r --arg re "^${PKG}_[0-9][^_]*_(all|amd64)[.]deb$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                  | head -1)
      [ -n "$ASSET_URL" ] || { echo "no .deb in releases for $REPO" >&2; exit 1; }
      curl -fsSL -o "${PKG}.deb" "$ASSET_URL"
      sh /release-check/airgap_release_check.sh "${PKG}.deb" "$ASSET_URL"

      # sysmanage-agent-python (ROADMAP 28.35): the generic agent .deb depends
      # on it where this release has an OpenSSL older than 3.5.  Take it from the
      # same release when this release needs it (it then installs with the
      # rest of apt-deps/).
      MAIN_DEB="$(ls "$PKG"_*.deb "$PKG".deb 2>/dev/null | head -1)"
      if dpkg-deb -f "$MAIN_DEB" Depends | grep -q sysmanage-agent-python; then
        SSLV=$(apt-cache show --no-all-versions libssl3t64 libssl3 2>/dev/null | awk "/^Version:/ {print \$2; exit}")
        if [ -z "$SSLV" ] || dpkg --compare-versions "$SSLV" lt 3.5; then
          PYURL=$(cat /release.json \
                  | jq -r --arg re "^sysmanage-agent-python_[0-9][^_]*_amd64[.]deb$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                  | head -1)
          [ -n "$PYURL" ] || { echo "OpenSSL $SSLV needs sysmanage-agent-python, and the release has none for amd64" >&2; exit 1; }
          curl -fsSL -o apt-deps/sysmanage-agent-python_amd64.deb "$PYURL"
          sh /release-check/airgap_release_check.sh apt-deps/sysmanage-agent-python_amd64.deb "$PYURL"
        fi
      fi

      # Recursive apt deps via apt-cache (Debian repos are configured
      # by default in the base image).  Same filter+loop pattern as
      # the Ubuntu builder -- see comment there for the rationale.
      DIRECT="$(dpkg-deb -f ${PKG}.deb Depends | tr "," "\n" \
                | awk "{print \$1}" | grep -v "^\\\${" | grep -vE "^$" | sort -u)"
      ROOTS="$DIRECT $EXTRAS"
      # restate comes from its own release here (no Debian apt source has it),
      # so the walk must also take ITS dependencies: restate needs gpgv, which
      # Debian 13 no longer installs (apt moved to sqv), 2026-12-22.
      for _r in restate/*-amd64.deb; do
        [ -f "$_r" ] || continue
        ROOTS="$ROOTS $(dpkg-deb -f "$_r" Depends | tr "," "\n" | awk "{print \$1}" | grep -v "^\\\${" | grep -vE "^(restate|restate-proxy)$" || true)"
      done
      cd apt-deps
      DEP_PKGS="$(apt-cache depends --recurse --no-recommends --no-suggests \
                                    --no-conflicts --no-breaks --no-replaces --no-enhances \
                                    $ROOTS \
                  | awk "/^[A-Za-z0-9]/ {print \$1}" \
                  | grep -v "<.*>" \
                  | grep -v ":" \
                  | sort -u)"
      echo "Resolved $(echo "$DEP_PKGS" | wc -l) candidate dep packages"
      _ok=0; _fail=0
      while IFS= read -r _pkg; do
        [ -z "$_pkg" ] && continue
        if apt-get download "$_pkg" >/dev/null 2>&1; then
          _ok=$((_ok+1))
        else
          _fail=$((_fail+1))
        fi
      done <<<"$DEP_PKGS"
      echo "downloaded $_ok apt deps; $_fail were unavailable/virtual"
      find . -maxdepth 1 -name "*.deb" ! -name "*_amd64.deb" ! -name "*_all.deb" -delete
      # Same legacy-vs-stable filter as the Ubuntu builder -- see the
      # comment there for the rationale.
      for _stable in $(ls *-stable_*.deb 2>/dev/null); do
        _legacy="${_stable%%-stable_*}"
        rm -f "${_legacy}"_*.deb 2>/dev/null || true
      done
      cd ..

      # The lock the package carries -> the Python files, hash-pinned (below).
      # Build the wheels with the Python the package postinst will use.  The
      # server package carries a helper that picks it: the system python3
      # where it is 3.11+, else a pinned, sha256-verified Python (Ubuntu
      # 22.04 ships 3.10).  --keep-archive puts that archive in the bundle,
      # where the install script points the postinst at it.  The agent
      # package has no helper and keeps the system python3.
      BUILD_PY=python3
      HELPER=usr/share/sysmanage/python/install-python-linux.sh
      if dpkg-deb --fsys-tarfile "$MAIN_DEB" | tar -xO "./$HELPER" > /tmp/pyhelper.sh 2>/dev/null \
         && [ -s /tmp/pyhelper.sh ]; then
        BUILD_PY="$(sh /tmp/pyhelper.sh --prefix /tmp/py --keep-archive /out/python)"
      fi
      # The pinned build records clang and llvm-ar; build with gcc and ar.
      export CC=gcc CXX=g++ AR=ar
      # A package with requirements-lock.txt installs exactly those files,
      # each held to its hash (ROADMAP 28.28): carry those, not a fresh
      # resolution of requirements-prod.txt, whose newer versions and locally
      # built wheels the lock refuses (the offline install then failed).
      # A package without the lock is refused (airgap_pinned_wheels.sh).
      LOCK=/tmp/requirements-lock.txt
      PIPLOCK=/tmp/requirements-lock-pip.txt
      dpkg-deb --fsys-tarfile "$MAIN_DEB" | tar -xO "$(dirname "$REQ_PATH")/requirements-lock.txt" > "$LOCK" 2>/dev/null || true
      dpkg-deb --fsys-tarfile "$MAIN_DEB" | tar -xO "$(dirname "$REQ_PATH")/requirements-lock-pip.txt" > "$PIPLOCK" 2>/dev/null || true
      LOCK_OPTIONAL=$([ "$PKG" = sysmanage-agent ] && echo 1 || echo 0) \
        sh /hashpin/airgap_pinned_wheels.sh "$BUILD_PY" "$LOCK" wheels "$PIPLOCK"
      # A flat apt repository over every .deb on the media (the package,
      # apt-deps/, restate/, sysmanage-nginx/): install.sh lets apt choose
      # from it, as an online install would.
      cd /out && dpkg-scanpackages --multiversion . /dev/null > Packages
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  _write_deb_installer "$outdir"
  log "[$platform] done -- $(find "$outdir/apt-deps" -name '*.deb' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# ----- Fedora / RHEL / openSUSE / Alpine -----------------------------------
#
# All four use the same pattern as Debian: spin up a distro container,
# fetch the platform-specific installer from GitHub Releases, resolve
# the native-package dep closure with the distro's tooling, pip-wheel
# the Python deps.  The asset-name regex differs per platform because
# the build matrix uses different filename conventions; comments call
# out the assumption so it's clear what to adjust if releases use
# different names.

build_fedora() {
  local platform="$1"           # e.g. fedora-40
  local ver="${platform#fedora-}"
  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"

  log "[$platform] docker run fedora:$ver to fetch .rpm + dnf deps + wheels"
  docker run --rm \
    "${HASHPIN_MOUNTS[@]}" \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH_RPM="${REQ_PATH_IN_RPM#/}" \
    -e EXTRAS="$EXTRAS_RPM" \
    -e EXTRA_COPR="$EXTRA_COPR_NAME" \
    "fedora:$ver" bash -euxc '
      # dnf-plugins-core provides the `dnf download` subcommand --
      # absent in stock fedora images, so without it the download
      # step below silently no-ops and we ship a Fedora bundle with
      # only the main .rpm and no transitive deps.
      dnf install -y -q \
        curl jq python3 python3-pip python3-devel \
        gcc libffi-devel openssl-devel libpq-devel \
        cpio rpm-build dnf-plugins-core createrepo_c
      # The agent also carries restate (25.9): its own COPR.
      if [ -n "$EXTRA_COPR" ]; then dnf -y copr enable "$EXTRA_COPR"; fi
      cd /out
      mkdir -p rpm-deps wheels

      # Asset name pattern: build-centos (build-and-release.yml:353)
      # produces ONE generic ``sysmanage-agent-<ver>-*.rpm`` with no
      # platform discriminator in the filename -- it covers Fedora/RHEL
      # both.  We pick "any .rpm that does NOT have opensuse or sles in
      # the name" (those come from build-opensuse and are NOT cross-
      # compatible).
      ASSET_URL=$(cat /release.json \
                  | jq -r --arg re "^${PKG}-[0-9][^/]*[.](noarch|x86_64)[.]rpm$" ".assets[] | select(.name | test(\$re)) | select(.name | test(\"opensuse|sles|el9|azl|src\") | not) | .browser_download_url" \
                  | head -1)
      [ -n "$ASSET_URL" ] || { echo "no generic .rpm in releases for $REPO" >&2; exit 1; }
      curl -fsSL -o "${PKG}.rpm" "$ASSET_URL"
      sh /release-check/airgap_release_check.sh "${PKG}.rpm" "$ASSET_URL"

      # Download the full dependency closure of the rpm into rpm-deps.
      # This must work on BOTH dnf4 (Fedora 40, Rocky 9) and dnf5
      # (Fedora 41+): dnf5 rejects ``dnf download --resolve ./local.rpm``
      # ("No package ./x.rpm available") and ``dnf install --downloadonly``
      # does not take --destdir.  Portable path: read the rpm Requires and
      # let dnf download those by name (plus their transitive deps) from
      # the repos; the main rpm itself is already fetched above.
      REQS=$(rpm -qpR "${PKG}.rpm" | awk "{print \$1}" \
             | grep -vE "^(rpmlib|config\\(|/|python\\(abi\\))" | sort -u)
      # --alldeps: the whole closure, not only what this container lacks
      # (updated above, it held a newer openssl-libs and the like, so the
      # offline install failed); this architecture and noarch only (the
      # i686 multilib copies pulled requires nothing on the media met).
      dnf download --resolve --alldeps --arch="$(uname -m)" --arch=noarch --destdir=rpm-deps $REQS || true
      # Pull the extra product-specific roots (e.g. postgresql-server)
      # and their transitive deps too.
      for _extra in $EXTRAS; do
        dnf download --resolve --alldeps --arch="$(uname -m)" --arch=noarch --destdir=rpm-deps "$_extra" || true
      done
      # Drop the main package out of rpm-deps if dnf staged it there.
      find rpm-deps -maxdepth 1 -name "${PKG}-*.rpm" -delete 2>/dev/null || true
      # The media install from rpm-deps as a repository (see
      # _write_rpm_installer): dnf takes only what the host lacks.
      createrepo_c -q rpm-deps

      # The lock the package carries -> the Python files, hash-pinned (see the
      # Debian builder); a package without the lock is refused.
      LOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock.txt"
      PIPLOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock-pip.txt"
      # rpm2archive first: rpm2cpio stops at "files over 4GB not supported
      # by cpio" on packages that carry 64-bit sizes (the agent RPMs).
      { rpm2archive - < "${PKG}.rpm" | tar -xzf - "$LOCK" "$PIPLOCK"; } 2>/dev/null \
        || rpm2cpio "${PKG}.rpm" | cpio -id "$LOCK" "$PIPLOCK" 2>/dev/null || true
      LOCK_OPTIONAL=$([ "$PKG" = sysmanage-agent ] && echo 1 || echo 0) \
        sh /hashpin/airgap_pinned_wheels.sh python3 "$LOCK" wheels "$PIPLOCK"
      # What cpio extracted is not media.
      rm -rf ./opt
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  _write_rpm_installer "$outdir" "dnf"
  _stage_openbao "$outdir" rpm
  log "[$platform] done -- $(find "$outdir/rpm-deps" -name '*.rpm' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# RHEL/Rocky/Alma -- Rocky Linux 9 is the freely-available stand-in.
build_rhel() {
  local platform="$1"           # e.g. rhel-9
  local ver="${platform#rhel-}"
  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"

  log "[$platform] docker run rockylinux:$ver to fetch .rpm + dnf deps + wheels"
  docker run --rm \
    "${HASHPIN_MOUNTS[@]}" \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH_RPM="${REQ_PATH_IN_RPM#/}" \
    -e EXTRAS="$EXTRAS_RPM" \
    "rockylinux:$ver" bash -euxc '
      # dnf-plugins-core provides `dnf download`; Rocky 9 stock image
      # ships without it.  Use python3.12 (AppStream) -- Rocky/RHEL 9 ships
      # python3 = 3.9 by default, but the server requires >= 3.12 (e.g.
      # fastapi 0.129.0 dropped 3.9), so wheels must be built for 3.12.
      dnf install -y -q --allowerasing \
        curl jq python3.12 python3.12-pip python3.12-devel \
        gcc libffi-devel openssl-devel libpq-devel \
        cpio dnf-plugins-core createrepo_c
      cd /out
      mkdir -p rpm-deps wheels

      # Prefer the EL9-specific RPM (sysmanage-<ver>-1.el9.x86_64.rpm) --
      # its python3.12 deps resolve on Rocky/RHEL 9, where the generic
      # CentOS RPM (Requires: python3 >= 3.12) is unsatisfiable.  Fall
      # back to the generic non-openSUSE RPM for older releases that
      # predate the el9 build.
      ASSET_URL=$(cat /release.json \
                  | jq -r --arg re "^${PKG}-[0-9][^/]*[.]el9[.](x86_64|noarch)[.]rpm$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                  | head -1)
      if [ -z "$ASSET_URL" ]; then
        ASSET_URL=$(cat /release.json \
                    | jq -r --arg re "^${PKG}-[0-9][^/]*[.](noarch|x86_64)[.]rpm$" ".assets[] | select(.name | test(\$re)) | select(.name | test(\"opensuse|sles|el9|azl|src\") | not) | .browser_download_url" \
                    | head -1)
      fi
      [ -n "$ASSET_URL" ] || { echo "no el9/generic .rpm in releases for $REPO" >&2; exit 1; }
      curl -fsSL -o "${PKG}.rpm" "$ASSET_URL"
      sh /release-check/airgap_release_check.sh "${PKG}.rpm" "$ASSET_URL"

      # Download the full dependency closure of the rpm into rpm-deps.
      # Portable across dnf4 (Rocky 9) and dnf5: read the rpm Requires and
      # let dnf download those by name (plus their transitive deps); the
      # main rpm itself is already fetched above.
      REQS=$(rpm -qpR "${PKG}.rpm" | awk "{print \$1}" \
             | grep -vE "^(rpmlib|config\\(|/|python\\(abi\\))" | sort -u)
      # --alldeps: the whole closure, not only what this container lacks
      # (updated above, it held a newer openssl-libs and the like, so the
      # offline install failed); this architecture and noarch only (the
      # i686 multilib copies pulled requires nothing on the media met).
      dnf download --resolve --alldeps --arch="$(uname -m)" --arch=noarch --destdir=rpm-deps $REQS || true
      for _extra in $EXTRAS; do
        dnf download --resolve --alldeps --arch="$(uname -m)" --arch=noarch --destdir=rpm-deps "$_extra" || true
      done
      find rpm-deps -maxdepth 1 -name "${PKG}-*.rpm" -delete 2>/dev/null || true
      # The media install from rpm-deps as a repository (see
      # _write_rpm_installer): dnf takes only what the host lacks.
      createrepo_c -q rpm-deps

      # The lock the package carries -> the Python files, hash-pinned (see the
      # Debian builder); a package without the lock is refused.
      LOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock.txt"
      PIPLOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock-pip.txt"
      # rpm2archive first: rpm2cpio stops at "files over 4GB not supported
      # by cpio" on packages that carry 64-bit sizes (the agent RPMs).
      { rpm2archive - < "${PKG}.rpm" | tar -xzf - "$LOCK" "$PIPLOCK"; } 2>/dev/null \
        || rpm2cpio "${PKG}.rpm" | cpio -id "$LOCK" "$PIPLOCK" 2>/dev/null || true
      LOCK_OPTIONAL=$([ "$PKG" = sysmanage-agent ] && echo 1 || echo 0) \
        sh /hashpin/airgap_pinned_wheels.sh python3.12 "$LOCK" wheels "$PIPLOCK"
      # What cpio extracted is not media.
      rm -rf ./opt
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  _write_rpm_installer "$outdir" "dnf"
  _stage_openbao "$outdir" rpm
  log "[$platform] done -- $(find "$outdir/rpm-deps" -name '*.rpm' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# openSUSE Leap -- uses zypper, not dnf.  The build-opensuse matrix in
# the agent workflow targets Leap 15.5; bump as needed.
build_opensuse() {
  local platform="$1"           # opensuse-leap
  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"

  log "[$platform] docker run opensuse/leap:15.5 to fetch .rpm + zypper deps + wheels"
  docker run --rm \
    "${HASHPIN_MOUNTS[@]}" \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH_RPM="${REQ_PATH_IN_RPM#/}" \
    -e EXTRAS="$EXTRAS_RPM" \
    "opensuse/leap:15.5" bash -euxc '
      zypper -nq install -y \
        curl jq python311 python311-pip python311-devel \
        gcc libffi-devel libopenssl-devel postgresql-devel \
        cpio
      cd /out
      mkdir -p rpm-deps wheels

      # build-opensuse (matrix=opensuse-leap) produces a .rpm whose
      # filename contains "opensuse-leap" (build-and-release.yml:1905).
      # tumbleweed/sles have their own variants which we skip here.
      ASSET_URL=$(cat /release.json \
                  | jq -r --arg re "^${PKG}-[0-9][^/]*opensuse-leap[^/]*[.](x86_64|noarch)[.]rpm$" ".assets[] | select(.name | test(\$re)) | .browser_download_url" \
                  | head -1)
      [ -n "$ASSET_URL" ] || { echo "no opensuse-leap .rpm in releases for $REPO" >&2; exit 1; }
      curl -fsSL -o "${PKG}.rpm" "$ASSET_URL"
      sh /release-check/airgap_release_check.sh "${PKG}.rpm" "$ASSET_URL"

      # zypper does not have a clean "download recursive deps" verb the
      # way dnf does.  Best-effort: use rpm to query Requires, then
      # zypper download each.  This misses transitive closure; for a
      # fully reproducible bundle, rebuild the metadata via createrepo
      # in a follow-up.
      DIRECT_DEPS=$(rpm -qpR "${PKG}.rpm" | awk "{print \$1}" | grep -v "^rpmlib\\|^config(\\|^/" | sort -u)
      zypper -nq --pkg-cache-dir=rpm-deps download $DIRECT_DEPS $EXTRAS 2>/dev/null || true
      find rpm-deps -name "*.rpm" -exec cp {} rpm-deps/ \;
      find rpm-deps -mindepth 2 -type f -name "*.rpm" -delete 2>/dev/null || true
      find rpm-deps -mindepth 1 -type d -empty -delete 2>/dev/null || true

      # The lock the package carries -> the Python files, hash-pinned (see the
      # Debian builder); a package without the lock is refused.
      LOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock.txt"
      PIPLOCK="./$(dirname "$REQ_PATH_RPM")/requirements-lock-pip.txt"
      # rpm2archive first: rpm2cpio stops at "files over 4GB not supported
      # by cpio" on packages that carry 64-bit sizes (the agent RPMs).
      { rpm2archive - < "${PKG}.rpm" | tar -xzf - "$LOCK" "$PIPLOCK"; } 2>/dev/null \
        || rpm2cpio "${PKG}.rpm" | cpio -id "$LOCK" "$PIPLOCK" 2>/dev/null || true
      LOCK_OPTIONAL=$([ "$PKG" = sysmanage-agent ] && echo 1 || echo 0) \
        sh /hashpin/airgap_pinned_wheels.sh python3.11 "$LOCK" wheels "$PIPLOCK"
      # What cpio extracted is not media.
      rm -rf ./opt
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  _write_rpm_installer "$outdir" "zypper"
  _stage_openbao "$outdir" rpm
  log "[$platform] done -- $(find "$outdir/rpm-deps" -name '*.rpm' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# Alpine -- apk-based, uses musl libc.  Different filename pattern:
# .apk archives instead of .rpm/.deb.
build_alpine() {
  local platform="$1"           # e.g. alpine-3.22
  local ver="${platform#alpine-}"
  local outdir="$STAGING_DIR/linux-${platform}"
  mkdir -p "$outdir"

  log "[$platform] docker run alpine:$ver to fetch .apk + deps + wheels"
  docker run --rm \
    -v "$outdir:/out" \
    -v "$RELEASE_JSON:/release.json:ro" \
    "${RELEASE_CHECK_MOUNTS[@]}" \
    -e PKG="$PKG_NAME" \
    -e REPO="$(_gh_owner_repo)" \
    -e REQ_PATH_RPM="${REQ_PATH_IN_RPM#/}" \
    -e EXTRAS="$EXTRAS_APK" \
    -e ALPINE_NODOT="${ver//./}" \
    "alpine:$ver" sh -euxc '
      apk add --no-cache \
        curl jq python3 py3-pip python3-dev \
        gcc musl-dev libffi-dev openssl-dev postgresql-dev \
        bash
      cd /out
      mkdir -p apk-deps wheels

      # Alpine variants: the agent release publishes one package per
      # Alpine release, sysmanage-agent-<ver>-alpine<NNN>.apk (alpine322
      # for 3.22).  Take the one built for THIS release: the highest of
      # them all (until 2026-11-13) put a 3.22 package on 3.20 media.
      ASSET_URL=$(cat /release.json \
                  | jq -r --arg want "alpine${ALPINE_NODOT}.apk" ".assets[] | select(.name | endswith(\$want)) | .browser_download_url" \
                  | head -1)
      [ -n "$ASSET_URL" ] || { echo "no alpine${ALPINE_NODOT}.apk in releases for $REPO" >&2; exit 1; }
      curl -fsSL -o "${PKG}.apk" "$ASSET_URL"
      sh /release-check/airgap_release_check.sh "${PKG}.apk" "$ASSET_URL"

      # The release signs its Alpine packages with the sysmanage-release key
      # (scripts/sign-release-packages.sh, ROADMAP 28.6).  Its public half
      # comes from the package repository over https; the package must
      # verify with it here, and the media carries it so the target installs
      # without --allow-untrusted.  Before the key existed nothing is
      # published there: that media installs untrusted, as it always did.
      case "$PKG" in sysmanage-agent) KEYDIR=agent ;; *) KEYDIR=server ;; esac
      if curl -fsSL -o /tmp/sysmanage-release.rsa.pub \
           "https://repo.sysmanage.org/${KEYDIR}/alpine/sysmanage-release.rsa.pub"; then
        cp /tmp/sysmanage-release.rsa.pub /etc/apk/keys/
        apk verify "${PKG}.apk"
        cp /tmp/sysmanage-release.rsa.pub /out/
      else
        echo "no published sysmanage-release key: the media installs ${PKG} untrusted"
      fi

      # apk fetch --recursive walks the dep tree and writes .apk files
      # into the current dir.  --output-dir is supported by newer apk.
      ( cd apk-deps
        # Need the package metadata in apk DB; build a temp index from
        # the downloaded .apk so apk can resolve its deps.
        for dep in $(tar -xzf "../${PKG}.apk" -O .PKGINFO 2>/dev/null \
                     | awk -F " = " "/^depend = /{print \$2}" \
                     | awk "{print \$1}" | sort -u); do
          apk fetch --recursive --no-cache "$dep" 2>/dev/null || true
        done
        # Product-specific extras (e.g. postgresql for the server).
        for _extra in $EXTRAS; do
          apk fetch --recursive --no-cache "$_extra" 2>/dev/null || true
        done
      )

      # No Python files: the Alpine packages carry their modules, installed
      # hash-pinned when the package was built (installer/alpine/APKBUILD),
      # and nothing on the target runs pip.  (This used to build wheels
      # from the unpinned requirements list that nothing then read.)
    ' >"$outdir/build.log" 2>&1 \
    || { _linux_build_failed "$platform" "$outdir"; return; }

  # Alpine installer: trusts the bundled sysmanage-release key when the
  # media carries one (checked against the package above), else
  # apk add --allow-untrusted as before.
  cat > "$outdir/install.sh" <<EOF
#!/bin/sh
# Per-platform Alpine installer for ${PKG_NAME}.
set -eu
cd "\$(dirname "\$0")"
# Root already (OpenBSD and Alpine have no sudo by default), else sudo.
SUDO=sudo; [ "\$(id -u)" = 0 ] && SUDO=
if ! command -v apk >/dev/null 2>&1; then
  echo "ERROR: apk not found -- this subdirectory is for Alpine only." >&2
  exit 2
fi
MAIN_APK="\$(ls -1 *.apk 2>/dev/null | head -1)"
[ -n "\$MAIN_APK" ] || { echo "ERROR: no .apk found" >&2; exit 3; }
# apk-deps/ may be empty -- don't let the literal "apk-deps/*.apk"
# reach apk add or it'll error before installing anything.
DEP_COUNT=\$(ls -1 apk-deps/*.apk 2>/dev/null | wc -l)
# OpenBAO ships no .apk; place the bundled static binary so the package
# post-install finds it (offline) instead of trying to download it.
if [ -x openbao/bao ]; then
  \$SUDO install -m 755 openbao/bao /usr/local/bin/bao
fi
# The packages are signed: trust the release key the media carries (the
# Alpine dependencies are signed by Alpine's own keys, already trusted).
TRUST=--allow-untrusted
if [ -f sysmanage-release.rsa.pub ]; then
  \$SUDO install -m 644 sysmanage-release.rsa.pub /etc/apk/keys/sysmanage-release.rsa.pub
  TRUST=
fi
echo "Installing \$MAIN_APK + \$DEP_COUNT deps..."
if [ "\$DEP_COUNT" -gt 0 ]; then
  exec \$SUDO env PIP_NO_INDEX=1 PIP_FIND_LINKS="\$(pwd)/wheels" \\
       apk add --no-cache \$TRUST apk-deps/*.apk "\$MAIN_APK"
else
  exec \$SUDO env PIP_NO_INDEX=1 PIP_FIND_LINKS="\$(pwd)/wheels" \\
       apk add --no-cache \$TRUST "\$MAIN_APK"
fi
EOF
  chmod +x "$outdir/install.sh"
  _stage_openbao "$outdir" binary-linux
  log "[$platform] done -- $(find "$outdir/apk-deps" -name '*.apk' | wc -l) deps + $(find "$outdir/wheels" -name '*.whl' | wc -l) wheels"
}

# ----- Win / macOS / BSD: pull pre-built installers from GitHub Releases ---

# GitHub Releases asset names are predictable from the workflow's matrix
# build job -- sysmanage-agent_<ver>-windows-x64.msi etc.  We fetch the
# latest tagged release via the GH API (no auth needed for public repos)
# and download the assets matching this platform.

_gh_owner_repo() {
  case "$PRODUCT" in
    server) echo "bceverly/sysmanage" ;;
    agent)  echo "bceverly/sysmanage-agent" ;;
  esac
}

_fetch_latest_release_asset() {
  # $1 = include regex (matched against asset .name), $2 = exclude regex
  # (optional, "" for none), $3 = output path.
  #
  # The previous implementation used awk against the raw JSON and
  # tried to anchor patterns with `$` for end-of-line -- but GitHub's
  # pretty-printed JSON puts the URL inside quotes and often followed
  # by a comma, so end-of-line anchors never matched and every BSD/
  # macOS asset silently came back empty.  jq matches against the
  # asset .name field directly, which is the clean filename, so the
  # same regex anchors work as intended.
  # The download is held to the release's checksums like every other
  # release file (_release_asset_digests_match); it is removed if it fails.
  local include="$1" exclude="$2" outpath="$3"
  local repo; repo=$(_gh_owner_repo)
  local release name url
  release=$(_gh_api "$(_release_api_url "$repo")") || return 1
  _release_pq_ok "$release" || return 1
  IFS=$'\t' read -r name url < <(jq -r --arg inc "$include" --arg exc "${exclude:-^$}" \
      '.assets[] | select(.name | test($inc)) | select(.name | test($exc) | not) | [.name, .browser_download_url] | @tsv' \
      <<<"$release" | head -1) || true
  [[ -n "${url:-}" ]] || return 1
  curl -fsSL -o "$outpath" "$url" || { rm -f "$outpath"; return 1; }
  if ! _release_asset_digests_match "$release" "$outpath" "$name"; then
    rm -f "$outpath"
    return 1
  fi
}

# nginx for the Windows bundle.
#
# Windows is the only platform whose package manager cannot resolve nginx for
# us: the Linux builders pull it in automatically because it is a declared
# package dependency and they download full dependency closures, and the BSDs
# resolve it from their own pkg repos on the target.  Windows has neither, and
# nginx is NOT optional -- the backend serves no static files, so without it a
# Windows install has no web console at all.
#
# So an air-gapped Windows install must carry nginx with it.  install-nginx.ps1
# looks for nginx-<ver>.zip beside itself before reaching for the network, which
# is exactly what this stages.  Version and hash are pinned to match that
# script; if they drift the installer refuses the archive rather than extracting
# something unverified.
NGINX_WIN_VERSION="1.30.9"
NGINX_WIN_SHA256="db2abd0f1a9fcee92a07ecaeb929a721fe40efe1171ea8cecb3317297791559a"
# Our own SHA-512 of the same signature-checked archive (nginx.org publishes
# no digests); the bundle and the installer require both.
NGINX_WIN_SHA512="60dc2c0322f8ba229561bdf5783e508c73dcb993d69d36cff1543a12d7d1cd7ea09fc2295f815f664a28232840be874fc0cd45764980f9f135ac9f6bdc995262"

_stage_nginx_windows() {
  local outdir="$1"
  local zip="$outdir/nginx-${NGINX_WIN_VERSION}.zip"
  local url="https://nginx.org/download/nginx-${NGINX_WIN_VERSION}.zip"

  log "[nginx] fetching nginx ${NGINX_WIN_VERSION} for windows"
  if ! curl -fsSL -o "$zip" "$url"; then
    warn "[nginx] download failed - the Windows bundle will need network at install time"
    rm -f "$zip"
    return
  fi

  # Verify HERE, not only in the installer: a corrupt or substituted archive
  # baked into an air-gap bundle gets carried onto a disconnected network where
  # nobody can check it against upstream.
  local got got512
  got=$(sha256sum "$zip" | cut -d' ' -f1)
  got512=$(sha512sum "$zip" | cut -d' ' -f1)
  if [ "$got" != "$NGINX_WIN_SHA256" ] || [ "$got512" != "$NGINX_WIN_SHA512" ]; then
    warn "[nginx] checksum MISMATCH (expected sha256 $NGINX_WIN_SHA256 and sha512 ${NGINX_WIN_SHA512:0:16}..., got $got and ${got512:0:16}...) - not bundling"
    rm -f "$zip"
    return
  fi
  log "[nginx] staged verified nginx-${NGINX_WIN_VERSION}.zip into $(basename "$outdir")"
  _manifest nginx-windows windows "nginx-${NGINX_WIN_VERSION}.zip"
}

# A file of the product's latest release, as of its tag (the lock and the
# pins the release's installers carry), into $2; the checkout beside this
# one when the tag cannot be read.  Returns 1 when neither has it.
_release_file() {
  local rel="$1" out="$2" repo tag root
  repo=$(_gh_owner_repo)
  tag=$(_gh_api "$(_release_api_url "$repo")" | jq -r .tag_name) || tag=""
  if [[ -n "$tag" && "$tag" != null ]] \
      && curl -fsSL -o "$out" "https://raw.githubusercontent.com/${repo}/${tag}/${rel}" 2>/dev/null; then
    return 0
  fi
  root="$SCRIPT_DIR/.."
  [[ "$PRODUCT" == agent ]] && root="$SCRIPT_DIR/../../sysmanage-agent"
  [[ -f "$root/$rel" ]] || return 1
  warn "$rel could not be read at the release's tag ($tag); using the checkout's copy"
  cp "$root/$rel" "$out"
}

# The pinned CPython version (PBS_PYTHON) in a release file ($1).
_pinned_python_of() {
  sed -n 's/^PBS_PYTHON *= *"\([0-9.]*\)".*/\1/p' "$1" | head -1
}

# The product's pinned Python for macOS (both processors), from its helper
# script $2 (the agent's installer/macos-python/install-python-macos.sh, the
# server's installer/python/install-python-macos.sh), recorded as MANIFEST
# item $3: install.sh copies them to the folder that script looks in before
# it would download; it checks the pinned SHA-256 either way.  Prints the
# Python version.
_stage_macos_python() {
  local outdir="$1" rel="$2" id="$3" script
  script=$(mktemp "${TMPDIR:-/var/tmp}/sysmanage-pypin-XXXXXX")
  if ! _release_file "$rel" "$script"; then
    warn "[macos] $rel could not be read; no pinned Python on the media"
    rm -f "$script"; return
  fi
  local tag py
  tag=$(sed -n 's/^PBS_TAG="\([0-9]*\)".*/\1/p' "$script" | head -1)
  py=$(_pinned_python_of "$script")
  if [[ -z "$tag" || -z "$py" ]]; then
    warn "[macos] no PBS_TAG / PBS_PYTHON in $rel"; rm -f "$script"; return
  fi
  mkdir -p "$outdir/python"
  local triple archive want got
  for triple in aarch64-apple-darwin x86_64-apple-darwin; do
    archive="cpython-${py}+${tag}-${triple}-install_only_stripped.tar.gz"
    want=$(grep -A1 "TRIPLE=\"$triple\"" "$script" | sed -n 's/.*SHA256="\([0-9a-f]\{64\}\)".*/\1/p' | head -1)
    if ! curl -fsSL -o "$outdir/python/$archive" \
        "https://github.com/astral-sh/python-build-standalone/releases/download/${tag}/${archive}"; then
      warn "[macos] $archive did not download"; rm -f "$outdir/python/$archive"; continue
    fi
    got=$(sha256sum "$outdir/python/$archive" | cut -d' ' -f1)
    if [[ -z "$want" || "$want" != "$got" ]]; then
      warn "[macos] $archive does not match the SHA-256 the release pins -- left out"
      rm -f "$outdir/python/$archive"; continue
    fi
    # Literal IDs: tests/test_airgap_iso_manifest.py reads them from here.
    case "$id" in
      server-macos-python) _manifest server-macos-python macos "$archive" ;;
      *)                   _manifest agent-macos-python macos "$archive" ;;
    esac
  done
  rm -f "$script"
  printf '%s\n' "$py"
}

# The product's Python dependencies for each processor of $2 (windows or
# macos), for CPython $3: exactly the files of the release's
# requirements-lock.txt (and requirements-lock-pip.txt) that the target's pip
# picks, each held to both digests (scripts/airgap_wheels.py), in
# $1/wheels-<processor>/.  A locked project with no wheel for a processor is
# named in that folder's MISSING.txt and in the MANIFEST line.
_stage_wheels() {
  local outdir="$1" os="$2" python="$3" py="${AIRGAP_PYTHON:-$SCRIPT_DIR/../.venv/bin/python}"
  [[ -n "$python" ]] || { warn "[$os] no pinned Python version known; no wheel set on the media"; return; }
  local locks rel
  locks=$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-locks-XXXXXX")
  local lock_args=()
  for rel in requirements-lock.txt requirements-lock-pip.txt; do
    if _release_file "$rel" "$locks/$rel"; then
      lock_args+=("$locks/$rel")
    elif [[ "$rel" == requirements-lock.txt ]]; then
      warn "[$os] the release's requirements-lock.txt could not be read; no wheel set on the media"
      rm -rf "$locks"; return
    fi
  done
  local targets="macos-arm64 macos-x86_64" target proc dest count missing
  [[ "$os" == windows ]] && targets="windows-x64 windows-arm64"
  for target in $targets; do
    proc="${target#*-}"
    dest="$outdir/wheels-$proc"
    log "[$os] wheels for $proc (CPython $python)" >&2
    if ! "$py" "$SCRIPT_DIR/airgap_wheels.py" download "${lock_args[@]}" "$dest" \
        --target "$target" --python "$python" >/dev/null; then
      rm -rf "$dest"
      [[ "$ALLOW_PARTIAL_BUNDLE" == 1 ]] || die "[$os] the $proc wheel set failed (ALLOW_PARTIAL_BUNDLE=1 to ship without it)"
      warn "[$os] no $proc wheel set on the media"
      continue
    fi
    if [[ "$target" == macos-x86_64 && -f "$dest/MISSING.txt" ]]; then
      _stage_selfbuilt_wheels "$dest" "$python" "$py" "${lock_args[@]}"
    fi
    count=$(find "$dest" -name '*.whl' | wc -l)
    missing=""
    [[ -f "$dest/MISSING.txt" ]] && missing=", no wheel for: $(tr '\n' ' ' < "$dest/MISSING.txt")"
    if [[ "$os" == windows ]]; then
      _manifest windows-wheels windows "wheels-$proc: $count wheels${missing% }"
    else
      _manifest macos-wheels macos "wheels-$proc: $count wheels${missing% }"
    fi
  done
  rm -rf "$locks"
}

# The x86_64 macOS wheels the release built (installer/macos-wheels/build.sh,
# .github/workflows/macos-x86_64-wheels.yml) for the projects $1/MISSING.txt
# names, PyPI having none: each wheel with its .sha256 and .sha512 from the
# release, and macos-x86_64-wheels.json, which names the locked source
# archive (both digests) each was built from.  scripts/airgap_wheels.py
# selfbuilt holds them to all of it and to the lock ($4...), copies them into
# $1 with requirements-lock-selfbuilt.txt (the .pkg's postinstall adds those
# digests to the lock) and takes them off MISSING.txt.  CPython $2, the
# build host's Python $3.  MACOS_SELFBUILT_WHEELS=DIR takes the same files
# from DIR (a local build.sh run) instead of the release.
_stage_selfbuilt_wheels() {
  local dest="$1" python="$2" py="$3" src out line
  shift 3
  if [[ -n "${MACOS_SELFBUILT_WHEELS:-}" ]]; then
    src="$MACOS_SELFBUILT_WHEELS"
  else
    src=$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-selfbuilt-XXXXXX")
    if ! _fetch_release_assets '(-macosx_[0-9_]+_x86_64[.]whl|^macos-x86_64-wheels[.]json)([.]sha(256|512))?$' '' "$src" >/dev/null; then
      warn "[macos] the release has no self-built x86_64 wheels; Intel Macs need the index for: $(tr '\n' ' ' < "$dest/MISSING.txt")"
      rm -rf "$src"
      return
    fi
  fi
  if out=$("$py" "$SCRIPT_DIR/airgap_wheels.py" selfbuilt "$@" "$dest" --from "$src" \
      --target macos-x86_64 --python "$python"); then
    while IFS= read -r line; do
      [[ "$line" == "SELFBUILT "* ]] || continue
      _manifest macos-selfbuilt-wheels macos "wheels-x86_64/${line#SELFBUILT }"
    done <<<"$out"
  else
    [[ "$ALLOW_PARTIAL_BUNDLE" == 1 ]] || die "[macos] the self-built x86_64 wheels failed their checks (ALLOW_PARTIAL_BUNDLE=1 to ship without them)"
    warn "[macos] the self-built x86_64 wheels failed their checks -- left out"
  fi
  [[ -n "${MACOS_SELFBUILT_WHEELS:-}" ]] || rm -rf "$src"
}

# A file that must carry a valid signature does not: recorded here, and the
# build stops once every platform has run (a background platform build
# cannot stop the script itself).
_signature_failure() {
  warn "$*"
  printf '%s\n' "$*" >> "$STAGING_DIR/SIGNATURE-FAILURES.txt"
}

# The Visual C++ runtime (2015-2022) for each processor: the server MSI's
# check-python.ps1 and the agent MSI's Python need it, and check-python.ps1
# would download it.  Microsoft's aka.ms link always serves the current
# build, so there is no SHA-256 to pin: the file must carry a valid
# Authenticode signature by Microsoft Corporation, checked here with
# osslsigncode against the pinned roots (scripts/airgap_authenticode.sh;
# a bad or missing signature fails the build), and by install-windows.ps1
# on the target before it runs it.
_stage_vcredist() {
  local outdir="$1" arch file
  for arch in x64 arm64; do
    file="$outdir/vc_redist.$arch.exe"
    if ! curl -fsSL -o "$file" "https://aka.ms/vs/17/release/vc_redist.$arch.exe"; then
      warn "[windows] vc_redist.$arch.exe did not download"; rm -f "$file"; continue
    fi
    if ! authenticode_verify "$file" "Microsoft Corporation"; then
      rm -f "$file"
      _signature_failure "[windows] vc_redist.$arch.exe is not validly signed by Microsoft Corporation"
      continue
    fi
    log "[windows] vc_redist.$arch.exe: Authenticode signature by Microsoft Corporation verified"
    _manifest vcredist-windows windows "vc_redist.$arch.exe"
  done
}

# A pin ($1: PgZipName, PgZipSha256, PgZipSha512) from install-windows.ps1,
# which checks the same values on the target: one source for both.
_pg_windows_pin() {
  sed -n "s/^\\\$$1 = \"\\([^\"]*\\)\".*/\\1/p" \
    "$SCRIPT_DIR/../installer/airgap-bundle/install-windows.ps1" | head -1
}

# PostgreSQL for the Windows server: the EDB binaries zip install-windows.ps1
# installs and initializes when the host has no PostgreSQL (x64; EnterpriseDB
# publishes no ARM64 build, so ARM64 hosts run it under Windows' x64
# emulation, with vc_redist.x64.exe from the same media).  Held to the pinned SHA-256
# AND SHA-512, and every .exe and .dll in its bin and lib folders must be
# validly signed by EnterpriseDB Corporation; otherwise the build fails.
_stage_postgresql_windows() {
  local outdir="$1" name sha256 sha512 zip check
  name=$(_pg_windows_pin PgZipName)
  sha256=$(_pg_windows_pin PgZipSha256)
  sha512=$(_pg_windows_pin PgZipSha512)
  if [[ -z "$name" || ${#sha256} -ne 64 || ${#sha512} -ne 128 ]]; then
    _signature_failure "[postgresql] no PostgreSQL pins in install-windows.ps1"; return
  fi
  zip="$outdir/$name"
  log "[postgresql] fetching $name"
  if ! curl -fsSL -o "$zip" "https://get.enterprisedb.com/postgresql/$name"; then
    rm -f "$zip"; _signature_failure "[postgresql] $name did not download"; return
  fi
  if [[ "$(sha256sum "$zip" | cut -d' ' -f1)" != "$sha256" \
        || "$(sha512sum "$zip" | cut -d' ' -f1)" != "$sha512" ]]; then
    rm -f "$zip"; _signature_failure "[postgresql] $name does not match its pinned SHA-256 and SHA-512"; return
  fi
  check=$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-pgsig-XXXXXX")
  unzip -q "$zip" 'pgsql/bin/*' 'pgsql/lib/*' -d "$check"
  if ! authenticode_verify_tree "EnterpriseDB Corporation" "$check/pgsql/bin" "$check/pgsql/lib"; then
    rm -rf "$check" "$zip"
    _signature_failure "[postgresql] $name: not every program and library is validly signed by EnterpriseDB Corporation"
    return
  fi
  rm -rf "$check"
  log "[postgresql] staged $name (SHA-256 + SHA-512 pinned, EnterpriseDB signatures verified)"
  _manifest postgresql-windows windows "$name"
}

build_windows() {
  local outdir="$STAGING_DIR/windows"
  mkdir -p "$outdir"
  log "[windows] fetching the MSIs (and the agent's .exe bundles) from GitHub Releases"
  # sysmanage[-agent]-<ver>-windows-{x64,arm64}.msi; the agent also
  # publishes sysmanage-agent-<ver>-windows-{x64,arm64}.exe, which carries
  # the Visual C++ runtime the MSI's Python needs on a host without it.
  local names n
  if names=$(_fetch_release_assets "^${PKG_NAME}-[0-9][^/]*-windows-(x64|arm64)[.](msi|exe)\$" '' "$outdir"); then
    for n in $names; do
      case "$n" in
        *.exe) _manifest agent-windows-bundle windows "$n" ;;
        *)     _manifest release-packages windows "$n" ;;
      esac
    done
    log "[windows] got $(wc -w <<<"$names") installer(s)"
  else
    warn "[windows] no Windows installer found in latest release -- skipping"
    _safe_rmdir "$outdir"
    return
  fi
  if [[ "$PRODUCT" == "server" ]]; then
    _stage_openbao "$outdir" binary-windows
    _stage_nginx_windows "$outdir"
    _stage_postgresql_windows "$outdir"
  else
    # The agent MSI carries its Python (installer/python/pinned_python.py's
    # version), not its dependencies: its install.ps1 takes them from the
    # install folder's wheels folder, which install-windows.ps1 fills.
    local pins; pins=$(mktemp "${TMPDIR:-/var/tmp}/sysmanage-pypin-XXXXXX")
    if _release_file installer/python/pinned_python.py "$pins"; then
      _stage_wheels "$outdir" windows "$(_pinned_python_of "$pins")"
    else
      warn "[windows] the agent's pinned_python.py could not be read; no wheel set on the media"
    fi
    rm -f "$pins"
  fi
  _stage_vcredist "$outdir"
  cp "$SCRIPT_DIR/../installer/airgap-bundle/install-windows.ps1" "$outdir/"
  local list; list=$(tr '\n' ' ' <<<"$names")
  cat > "$outdir/install.sh" <<EOF
#!/bin/sh
echo "Windows installs are run on the Windows host, from an elevated PowerShell:"
echo "  powershell -ExecutionPolicy Bypass -File <media>\\windows\\install-windows.ps1"
echo "It installs the Visual C++ runtime and puts the agent's wheels (or the"
echo "server's OpenBAO and nginx) where the MSI looks, then runs the MSI; for"
echo "the server, on a host with no PostgreSQL, it installs PostgreSQL first:"
echo "  ${list}"
EOF
  chmod +x "$outdir/install.sh"
}

# A pin (PG_ZIP_NAME, PG_ZIP_SHA256, PG_ZIP_SHA512, PG_TEAM) from
# installer/airgap-bundle/macos-postgresql.sh, which checks the same values on
# the Mac: one source for both.
_pg_macos_pin() {
  sed -n "s/^$1=\"\\([^\"]*\\)\".*/\\1/p" \
    "$SCRIPT_DIR/../installer/airgap-bundle/macos-postgresql.sh" | head -1
}

# PostgreSQL for the macOS server (ROADMAP 28.35, 2026-12-27): an air-gapped
# Mac has no Homebrew to install one from.  EnterpriseDB's macOS binaries zip
# (universal), held to the pinned SHA-256 AND SHA-512, and every program and
# library in its bin and lib folders must carry a valid Developer ID
# signature by EnterpriseDB's team (scripts/airgap_macho_sign.py, to the
# pinned Apple Root CA); otherwise the build fails.  macos-postgresql.sh
# installs and initializes it on a Mac with no PostgreSQL.
_stage_postgresql_macos() {
  local outdir="$1" name sha256 sha512 team zip check py="${AIRGAP_PYTHON:-$SCRIPT_DIR/../.venv/bin/python}"
  name=$(_pg_macos_pin PG_ZIP_NAME)
  sha256=$(_pg_macos_pin PG_ZIP_SHA256)
  sha512=$(_pg_macos_pin PG_ZIP_SHA512)
  team=$(_pg_macos_pin PG_TEAM)
  if [[ -z "$name" || -z "$team" || ${#sha256} -ne 64 || ${#sha512} -ne 128 ]]; then
    _signature_failure "[postgresql] no PostgreSQL pins in macos-postgresql.sh"; return
  fi
  zip="$outdir/$name"
  log "[postgresql] fetching $name"
  if ! curl -fsSL -o "$zip" "https://get.enterprisedb.com/postgresql/$name"; then
    rm -f "$zip"; _signature_failure "[postgresql] $name did not download"; return
  fi
  if [[ "$(sha256sum "$zip" | cut -d' ' -f1)" != "$sha256" \
        || "$(sha512sum "$zip" | cut -d' ' -f1)" != "$sha512" ]]; then
    rm -f "$zip"; _signature_failure "[postgresql] $name does not match its pinned SHA-256 and SHA-512"; return
  fi
  check=$(mktemp -d "${TMPDIR:-/var/tmp}/sysmanage-pgmacsig-XXXXXX")
  unzip -q "$zip" 'pgsql/bin/*' 'pgsql/lib/*' -d "$check"
  if ! "$py" -I "$SCRIPT_DIR/airgap_macho_sign.py" verify-tree --team "$team" "$check/pgsql/bin" "$check/pgsql/lib"; then
    rm -rf "$check" "$zip"
    _signature_failure "[postgresql] $name: not every program and library is validly signed by EnterpriseDB ($team)"
    return
  fi
  rm -rf "$check"
  cp "$SCRIPT_DIR/../installer/airgap-bundle/macos-postgresql.sh" "$outdir/"
  log "[postgresql] staged $name (SHA-256 + SHA-512 pinned, Developer ID signatures verified)"
  _manifest postgresql-macos macos "$name"
}

build_macos() {
  local outdir="$STAGING_DIR/macos"
  mkdir -p "$outdir"
  log "[macos] fetching .pkg from GitHub Releases"
  # build-macos uploads <product>-<ver>-macos.pkg.  Must specifically match
  # "macos" since the BSDs also produce .pkg files.
  if _fetch_latest_release_asset "^${PKG_NAME}-[0-9][^/]*macos[^/]*[.]pkg\$" '' "$outdir/${PKG_NAME}.pkg"; then
    log "[macos] got .pkg"
    _manifest release-packages macos "${PKG_NAME}.pkg"
  else
    warn "[macos] no macos .pkg found in latest release -- skipping"
    _safe_rmdir "$outdir"
    return
  fi
  local py
  if [[ "$PRODUCT" == "server" ]]; then
    _stage_openbao "$outdir" binary-darwin
    _stage_postgresql_macos "$outdir"
    py=$(_stage_macos_python "$outdir" installer/python/install-python-macos.sh server-macos-python)
  else
    py=$(_stage_macos_python "$outdir" installer/macos-python/install-python-macos.sh agent-macos-python)
  fi
  _stage_wheels "$outdir" macos "$py"
  # Where the .pkg's postinstall looks for the pinned Python (python/) and
  # the wheel set (wheels/).
  local BASE_DIR=/opt/sysmanage-agent/installer
  [[ "$PRODUCT" == "server" ]] && BASE_DIR=/usr/local/lib/sysmanage/installer
  cat > "$outdir/install.sh" <<EOF
#!/bin/sh
# macOS installer for ${PKG_NAME}: places what the .pkg would otherwise
# download, then runs the .pkg.
set -eu
cd "\$(dirname "\$0")"
ARCH="\$(uname -m)"
# OpenBAO (server): the .pkg's postinstall uses /usr/local/bin/bao when it
# is there instead of downloading it.
BAO=openbao/bao
[ "\$ARCH" = x86_64 ] && BAO=openbao/x86_64/bao
if [ -x "\$BAO" ]; then
  sudo mkdir -p /usr/local/bin
  sudo cp "\$BAO" /usr/local/bin/bao && sudo chmod 755 /usr/local/bin/bao
fi
# The pinned Python and this processor's wheel set: the .pkg's postinstall
# takes them from here (install-python-macos.sh checks the pinned SHA-256,
# pip installs with --no-index from wheels/, each file held to both digests).
BASE=${BASE_DIR}
WHEELS=wheels-arm64
[ "\$ARCH" = x86_64 ] && WHEELS=wheels-x86_64
sudo rm -rf "\$BASE/wheels"
sudo mkdir -p "\$BASE/python"
if [ -d python ]; then
  sudo cp python/*.tar.gz "\$BASE/python/"
fi
if [ -d "\$WHEELS" ]; then
  [ -f "\$WHEELS/MISSING.txt" ] && echo "WARNING: no wheel on the media for: \$(cat "\$WHEELS/MISSING.txt")" >&2
  sudo cp -R "\$WHEELS" "\$BASE/wheels"
fi
# Server: PostgreSQL where the Mac has none (macos-postgresql.sh checks the
# zip's pins and every program's code signature first), and sysmanage-nginx
# where it has no nginx: the .pkg's postinstall serves the site with it.
if [ -f macos-postgresql.sh ]; then
  sudo sh ./macos-postgresql.sh install
fi
NGINX_TGZ="\$(ls sysmanage-nginx/sysmanage-nginx-*-macos-"\$ARCH".tar.gz 2>/dev/null | head -1)" || true
if [ -n "\$NGINX_TGZ" ] && ! command -v nginx >/dev/null 2>&1; then
  echo "Installing sysmanage-nginx from the media (\$NGINX_TGZ)"
  sudo tar -xzpf "\$NGINX_TGZ" -C /
fi
sudo installer -pkg ${PKG_NAME}.pkg -target /
# Not kept: a later online upgrade must not be held to these files.
sudo rm -rf "\$BASE/wheels"
if [ -f macos-postgresql.sh ]; then
  sudo sh ./macos-postgresql.sh configure
fi
EOF
  chmod +x "$outdir/install.sh"
}

# The URL of the release asset named $2 in the release JSON $1, or "".
_release_asset_url() {
  jq -r --arg n "$2" '.assets[] | select(.name == $n) | .browser_download_url' <<<"$1" | head -1
}

# Where the release JSON $1's verified signed checksum lists are kept (one
# file, every list concatenated), or "" outside a build.
_release_signed_list() {
  [[ -n "${GH_API_CACHE:-}" ]] || return 0
  local id; id=$(jq -j '.tag_name // .id // "release"' <<<"$1" | tr -c 'A-Za-z0-9._-' '_')
  echo "$GH_API_CACHE/signed-sha512-$id.txt"
}

# 0 when the file $2 (asset $3) matches every checksum sidecar the release
# JSON $1 publishes for it: .sha512 (ROADMAP 28.28) and the transition's
# .sha256.  A sidecar that cannot be read counts as a mismatch.  When the
# release has ML-DSA-87 signed checksum lists (_release_pq_ok verified them),
# the file must also be listed there with the same SHA-512: the sidecars come
# from the same release as the file, so only the signed list vouches for it.
_release_asset_digests_match() {
  local release="$1" file="$2" name="$3" bits sum want got list
  for bits in 512 256; do
    sum=$(_release_asset_url "$release" "$name.sha$bits")
    [[ -n "$sum" ]] || continue
    want=$(curl -fsSL "$sum" | awk '{print $1; exit}') || want=""
    got=$("sha${bits}sum" "$file" | cut -d' ' -f1)
    if [[ "$want" != "$got" ]]; then
      warn "$name does not match its .sha$bits in the release -- left out"
      return 1
    fi
  done
  list=$(_release_signed_list "$release")
  [[ -n "$list" && -s "$list" ]] || return 0
  want=$(awk -v n="$name" '{ f = $2; sub(/^\*/, "", f); sub(/^\.\//, "", f) } f == n { print $1; exit }' "$list")
  if [[ -z "$want" ]]; then
    warn "$name is not in the release's signed checksum lists (SHA512SUMS*.txt) -- left out"
    return 1
  fi
  if [[ "$want" != "$(sha512sum "$file" | cut -d' ' -f1)" ]]; then
    warn "$name does not match the release's signed checksum list -- left out"
    return 1
  fi
  return 0
}

# The release's signed checksum lists (ROADMAP 28.18): SHA512SUMS.txt, and
# any SHA512SUMS-<part>.txt attached later (attach-macos-late signs its own),
# each with a .pq.sig.  Once a public key is pinned beside
# scripts/release-pq-sign.sh, a release with a bad ML-DSA-87 signature on any
# of them is refused whole; the verified lists are kept
# (_release_signed_list) and every file taken from the release must be in
# them.  No signed list at all (an older release) is accepted on the per-file
# sidecars, as before.
_release_pq_ok() {
  local release="$1" pinned="$SCRIPT_DIR/release-pq-public-key.pem"
  [[ -f "$pinned" ]] || return 0
  local list names name sums sig work rc=0
  list=$(_release_signed_list "$release")
  [[ -n "$list" && -s "$list" ]] && return 0  # verified earlier in this build
  names=$(jq -r '.assets[].name | select(test("^SHA512SUMS([-][A-Za-z0-9_.-]+)?[.]txt$"))' <<<"$release")
  work=$(mktemp -d)
  : > "$work/verified.txt"
  for name in $names; do
    sums=$(_release_asset_url "$release" "$name")
    sig=$(_release_asset_url "$release" "$name.pq.sig")
    [[ -n "$sig" ]] || continue
    if curl -fsSL -o "$work/$name" "$sums" && curl -fsSL -o "$work/$name.pq.sig" "$sig"; then
      if bash "$SCRIPT_DIR/release-pq-sign.sh" verify "$work/$name" "$pinned" >&2; then
        cat "$work/$name" >> "$work/verified.txt"
      else
        rc=1
      fi
    else
      warn "could not download the release's signed checksum list $name"
      rc=1
    fi
  done
  if [[ "$rc" -eq 0 && -n "$list" && -s "$work/verified.txt" ]]; then
    cp "$work/verified.txt" "$list"
  fi
  rm -rf "$work"
  return "$rc"
}

# Every asset of the product's latest release whose name matches $1 (and
# not $2, "" for none) into directory $3.  An asset with a .sha512 or .sha256
# sidecar in the release is kept only when it matches every one.  Prints the
# names kept; returns 1 when none was.
_fetch_release_assets() {
  local include="$1" exclude="$2" dir="$3"
  local repo; repo=$(_gh_owner_repo)
  local release
  release=$(_gh_api "$(_release_api_url "$repo")") || return 1
  if ! _release_pq_ok "$release"; then
    warn "the latest ${repo} release's checksum list has a BAD ML-DSA-87 signature -- nothing taken from it"
    return 1
  fi
  mkdir -p "$dir"
  local name url kept=0
  while IFS=$'\t' read -r name url; do
    [[ -n "$name" ]] || continue
    curl -fsSL -o "$dir/$name" "$url" || { warn "$name did not download"; rm -f "$dir/$name"; continue; }
    if ! _release_asset_digests_match "$release" "$dir/$name" "$name"; then
      rm -f "$dir/$name"
      continue
    fi
    printf '%s\n' "$name"
    kept=$((kept + 1))
  done < <(jq -r --arg inc "$include" --arg exc "${exclude:-^$}" \
      '.assets[] | select(.name | test($inc)) | select(.name | test($exc) | not) | [.name, .browser_download_url] | @tsv' \
      <<<"$release")
  (( kept > 0 ))
}

# sysmanage-nginx (the server's nginx with OpenSSL 3.5, for post-quantum key
# exchange where the system's nginx cannot do it): every package of the
# release for this platform goes in <platform>/sysmanage-nginx/.  It is
# optional, so install.sh does not install it; the server's postinstall
# message names it, and the platform's install.sh says where it is.
# Server only.
_nginx_pattern() {
  case "$1" in
    ubuntu-*|debian-*)          echo '^sysmanage-nginx_[0-9][^_]*_amd64[.]deb$' ;;
    fedora-*|rhel-*|opensuse-*) echo '^sysmanage-nginx-[0-9][^/]*[.]x86_64[.]rpm$' ;;
    alpine-*)                   echo '^sysmanage-nginx-[0-9][^/]*-alpine-x86_64[.]apk$' ;;
    freebsd)                    echo '^sysmanage-nginx-[0-9][^/]*[.]pkg$' ;;
    netbsd)                     echo '^sysmanage-nginx-[0-9][^/]*[.]tgz$' ;;
    openbsd)                    echo '^sysmanage-nginx-[0-9][^/]*-openbsd[0-9a-z_-]*[.]tgz$' ;;
    macos)                      echo '^sysmanage-nginx-[0-9][^/]*-macos-(arm64|x86_64)[.]tar[.]gz$' ;;
    *)                          echo "" ;;
  esac
}

fetch_sysmanage_nginx() {
  local p="$1"
  [[ "$PRODUCT" == "server" ]] || return 0
  local pattern; pattern=$(_nginx_pattern "$p")
  [[ -n "$pattern" ]] || return 0
  local dir; dir="$(_platform_dir "$p")/sysmanage-nginx"
  local names exclude=""
  [[ "$p" == netbsd ]] && exclude='openbsd'
  if names=$(_fetch_release_assets "$pattern" "$exclude" "$dir"); then
    local n
    for n in $names; do _manifest sysmanage-nginx "$p" "$n"; done
    log "[$p] sysmanage-nginx: $(wc -w <<<"$names") package(s)"
  else
    warn "[$p] sysmanage-nginx: the release has no package for this platform"
    rm -rf "$dir"
  fi
}

# The cross-built stand-ins for what the OS's repository cannot supply to
# the media (ROADMAP 28.35, decided 2026-12-22): FreeBSD has no package
# repository for riscv64 / powerpc64le, and pkgsrc publishes no checksum
# list for NetBSD riscv64.  The server's release carries the PostgreSQL
# server (sysmanage-postgresqlNN-server-...), the agent's NetBSD sudo
# (sysmanage-sudo-...); each is checked against the release's .sha256 and
# goes in <platform>/cross/, where scripts/airgap_bsd_local.py resolves the
# dependencies from (sysmanage-nginx comes from fetch_sysmanage_nginx).
_cross_pattern() {
  case "$PRODUCT:$1" in
    server:freebsd) echo '^sysmanage-postgresql[0-9]+-server-[0-9][^/]*-freebsd-[a-z0-9_]+[.]pkg$' ;;
    server:netbsd)  echo '^sysmanage-postgresql[0-9]+-server-[0-9][^/]*-netbsd[0-9]+-[a-z0-9_]+[.]tgz$' ;;
    agent:netbsd)   echo '^sysmanage-sudo-[0-9][^/]*-netbsd[0-9]+-[a-z0-9_]+[.]tgz$' ;;
    *)              echo "" ;;
  esac
}

fetch_cross_standins() {
  local p="$1"
  local pattern; pattern=$(_cross_pattern "$p")
  [[ -n "$pattern" ]] || return 0
  local dir; dir="$(_platform_dir "$p")/cross"
  local names
  if names=$(_fetch_release_assets "$pattern" "" "$dir"); then
    local n
    for n in $names; do _manifest cross-built-dependency "$p" "$n"; done
    log "[$p] cross-built stand-ins: $(wc -w <<<"$names") package(s)"
  else
    warn "[$p] the release has no cross-built stand-ins (riscv64 / powerpc64le dependencies)"
    rm -rf "$dir"
  fi
}

# BSD builders fetch the platform's pre-built packages from GitHub Releases:
# every release and processor the product is built for, into packages/, and
# install.sh picks the one for the host (uname).  Their operating-system
# dependencies (sudo, Python modules, nginx, PostgreSQL) go in deps/<key>/,
# resolved and checksum-checked against the OS's own signed repository by
# scripts/airgap_bsd_deps.py; install.sh installs them first through
# bsd-deps.sh.  No Python wheels: the BSD packages vendor their venv.

_write_bsd_installer() {
  local outdir="$1" os="$2"
  cat > "$outdir/install.sh" <<BSDINSTALL
#!/bin/sh
# Per-platform BSD installer for ${PKG_NAME}: picks the package built for
# this release and processor from packages/.
set -eu
cd "\$(dirname "\$0")"
# Root already (OpenBSD and Alpine have no sudo by default), else sudo.
SUDO=sudo; [ "\$(id -u)" = 0 ] && SUDO=
PKG="${PKG_NAME}"
OS="${os}"
MAJOR="\$(uname -r | cut -d. -f1)"
NODOT="\$(uname -r | tr -d .)"
ARCH="\$(uname -p 2>/dev/null || uname -m)"
case "\$ARCH" in x86_64) ARCH=amd64 ;; arm64) ARCH=aarch64 ;; esac
pick() { for f in "\$@"; do [ -f "\$f" ] && { echo "\$f"; return 0; }; done; return 1; }
ARTIFACT=""
case "\$OS" in
  freebsd)
    if [ "\$ARCH" = amd64 ]; then
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-freebsd\$MAJOR-amd64.pkg packages/\$PKG-[0-9]*-freebsd\$MAJOR.pkg)" || true
    else
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-freebsd\$MAJOR-\$ARCH.pkg)" || true
    fi ;;
  netbsd)
    if [ "\$ARCH" = amd64 ]; then
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-netbsd\$MAJOR-amd64.tgz packages/\$PKG-[0-9]*-netbsd\$MAJOR.tgz packages/\$PKG-[0-9]*-netbsd.tgz)" || true
      # The release names its NetBSD 10 amd64 agent build without a suffix
      # (<pkg>-<version>.tgz).
      if [ -z "\$ARTIFACT" ]; then
        for f in packages/\$PKG-[0-9]*.tgz; do
          case "\${f#packages/\$PKG-}" in *-*) ;; *) [ -f "\$f" ] && ARTIFACT="\$f" ;; esac
        done
      fi
    else
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-netbsd\$MAJOR-\$ARCH.tgz)" || true
    fi ;;
  openbsd)
    if [ "\$ARCH" = amd64 ]; then
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-openbsd\$NODOT-amd64.tgz packages/\$PKG-[0-9]*-openbsd\$NODOT.tgz)" || true
    else
      ARTIFACT="\$(pick packages/\$PKG-[0-9]*-openbsd\$NODOT-arm64.tgz packages/\$PKG-[0-9]*-openbsd\$NODOT-\$ARCH.tgz)" || true
    fi ;;
esac
if [ -z "\$ARTIFACT" ]; then
  echo "ERROR: no \$PKG package for \$OS \$(uname -r) \$ARCH on this media; it has:" >&2
  ls packages >&2
  exit 3
fi
# FreeBSD riscv64 / powerpc64le have no package repository to bootstrap
# pkg(8) from; the agent's own pkg build is on the media.
if [ "\$OS" = freebsd ] && ! pkg -N >/dev/null 2>&1; then
  TOOL="\$(pick packages/pkg-[0-9]*_freebsd\${MAJOR}_\$ARCH.pkg)" || TOOL=""
  if [ -n "\$TOOL" ]; then
    WORK="\$(mktemp -d)"
    tar -xf "\$TOOL" -C "\$WORK" /usr/local/sbin/pkg-static
    \$SUDO "\$WORK/usr/local/sbin/pkg-static" add "\$TOOL"
    rm -rf "\$WORK"
  fi
fi
# The operating-system packages ours depend on, from deps/ (no network).
KEY=""
if [ -f bsd-deps.sh ]; then
  . ./bsd-deps.sh
  KEY="\$(bsd_deps_key "\$OS" "\$MAJOR" "\$NODOT" "\$ARCH")"
  bsd_install_deps "\$OS" "\$KEY"
fi
# OpenBAO ships no BSD package; place the bundled static binary so the
# package post-install finds it (offline) instead of trying to fetch it.
BAO=openbao/bao
[ "\$ARCH" = aarch64 ] && BAO=openbao/arm64/bao
if [ -x "\$BAO" ]; then
  \$SUDO mkdir -p /usr/local/bin
  \$SUDO cp "\$BAO" /usr/local/bin/bao && \$SUDO chmod 755 /usr/local/bin/bao
fi
if [ -d sysmanage-nginx ]; then
  echo "sysmanage-nginx (nginx with post-quantum key exchange) is in \$(pwd)/sysmanage-nginx/"
fi
echo "Installing \$ARTIFACT"
if [ "\$OS" = freebsd ]; then
  exec \$SUDO pkg add -f "./\$ARTIFACT"
fi
if [ "\$OS" = openbsd ]; then
  # OpenBSD's pkg_add has no -f, and refuses a file not named after the
  # package's own name (@name in +CONTENTS: sysmanage-agent-X.Y.Z.Wp0, not the
  # release's -openbsd80 asset name).  The packages are not signed.
  WORK="\$(mktemp -d)"
  ART="\$(pwd)/\$ARTIFACT"
  NAME="\$(cd "\$WORK" && tar -xzf "\$ART" +CONTENTS && sed -n 's/^@name //p' +CONTENTS)"
  cp "\$ART" "\$WORK/\$NAME.tgz"
  RC=0
  \$SUDO env PKG_PATH="\$(pwd)/deps/\$KEY/" pkg_add -D unsigned "\$WORK/\$NAME.tgz" || RC=\$?
  rm -rf "\$WORK"
  exit "\$RC"
fi
# NetBSD: where the host trusts SysManage's package certificate,
# pkg_add requires its signature (bsd-deps.sh, bsd_netbsd_verify_conf).
CONF=""
if command -v bsd_netbsd_verify_conf >/dev/null 2>&1; then
  CONF="\$(bsd_netbsd_verify_conf "\$ARTIFACT")"
fi
RC=0
\$SUDO env PKG_PATH="\$(pwd)/deps/\$KEY" pkg_add -f \${CONF:+-C "\$CONF"} "./\$ARTIFACT" || RC=\$?
[ -z "\$CONF" ] || rm -f "\$CONF"
exit "\$RC"
BSDINSTALL
  chmod +x "$outdir/install.sh"
}

# The OS dependency closure of everything in $1 (see the comment above).
_stage_bsd_deps() {
  local outdir="$1" os="$2" py="${AIRGAP_PYTHON:-$SCRIPT_DIR/../.venv/bin/python}" out line
  cp "$SCRIPT_DIR/../installer/airgap-bundle/bsd-deps.sh" "$outdir/"
  out=$("$py" "$SCRIPT_DIR/airgap_bsd_deps.py" "$os" "$outdir" "$PRODUCT" "${BSD_DEPS_CACHE:-$HOME/.cache/sysmanage-airgap-bsd}") \
    || [[ "$ALLOW_PARTIAL_BUNDLE" == 1 ]] || die "[$os] OS dependencies failed (ALLOW_PARTIAL_BUNDLE=1 to ship without them)"
  while IFS= read -r line; do [[ -z "$line" ]] || _manifest bsd-os-dependencies "$os" "${line//$'\t'/ }"; done <<<"$out"
}

# $1 os, $2 package include regex.
_build_bsd() {
  local os="$1" include="$2"
  local outdir="$STAGING_DIR/$os"
  mkdir -p "$outdir"
  log "[$os] fetching every $os package from GitHub Releases"
  local names
  if names=$(_fetch_release_assets "$include" 'macos|^sysmanage-nginx' "$outdir/packages"); then
    local n
    for n in $names; do
      case "$n" in
        pkg-[0-9]*) _manifest freebsd-pkg-tool "$os" "$n" ;;
        *)          _manifest bsd-packages "$os" "$n" ;;
      esac
    done
    log "[$os] got $(wc -w <<<"$names") package(s)"
    _write_bsd_installer "$outdir" "$os"
    _stage_openbao "$outdir" "binary-$os"
    _stage_bsd_deps "$outdir" "$os"
  else
    warn "[$os] no $os package found in latest release -- skipping"
    _safe_rmdir "$outdir"
  fi
}

build_freebsd() {
  # <product>-<ver>-freebsd15.pkg (amd64), ...-freebsd15-<arch>.pkg, and the
  # agent's own pkg(8) builds pkg-<ver>_freebsd15_<arch>.pkg.
  _build_bsd freebsd "^(${PKG_NAME}-[0-9][^/]*-freebsd[0-9]+(-[a-z0-9_]+)?|pkg-[0-9][^/]*_freebsd[0-9]+_[a-z0-9_]+)[.]pkg\$"
}

build_netbsd() {
  # ...-netbsd11.tgz, ...-netbsd10-aarch64.tgz, and the agent's NetBSD 10
  # amd64 build, which the release names with no suffix: <pkg>-<version>.tgz.
  _build_bsd netbsd "^${PKG_NAME}-[0-9]([^/]*-netbsd[0-9]*(-[a-z0-9_]+)?|[0-9.]*)[.]tgz\$"
}

build_openbsd() {
  # Per OpenBSD release (and processor): the official prebuilt OpenBAO
  # binary runs on OpenBSD, so it is staged like the other BSDs.
  _build_bsd openbsd "^${PKG_NAME}-[0-9][^/]*-openbsd[0-9]+(-[a-z0-9_]+)?[.]tgz\$"
}

# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

# Dispatcher: route each platform key to its builder function.
# restate for an air-gapped site's backups (ROADMAP 25.9): where restate
# has no PPA or COPR the agent can reach (EL, openSUSE, Alpine, the BSDs),
# its own GitHub release's packages -- restate and restate-proxy -- go on
# the ISO under <platform>/restate/, each checked against the release's
# SHA256SUMS before it is kept.  Ubuntu and Fedora carry them in their
# dependency walk (EXTRAS_DEB / EXTRAS_RPM).  Debian's come from the
# release too (restate-VERSION-debian12-amd64.deb): its apt has no restate,
# so the dependency walk finds none.  Agent bundles only.
_restate_pattern() {
  case "$1" in
    rhel-*)            echo "\\.el${1#rhel-}\\.[a-z0-9_]+\\.rpm$" ;;
    debian-bookworm)   echo "-debian12-[a-z0-9]+\\.deb$" ;;
    debian-trixie)     echo "-debian13-[a-z0-9]+\\.deb$" ;;
    opensuse-leap)     echo "\\.opensuseleap[0-9.]*\\.[a-z0-9_]+\\.rpm$" ;;
    alpine-*)          echo "-r0-alpine${1#alpine-}-[a-z0-9_]+\\.apk$" ;;
    freebsd)           echo "-freebsd-[0-9.]+-[a-z0-9_]+\\.pkg$" ;;
    netbsd)            echo "-netbsd-[0-9.]+-[a-z0-9_]+\\.tgz$" ;;
    openbsd)           echo "-openbsd-[0-9.]+-[a-z0-9_]+\\.tgz$" ;;
    *)                 echo "" ;;
  esac
}

_platform_dir() {
  case "$1" in
    freebsd|netbsd|openbsd|macos|windows) echo "$STAGING_DIR/$1" ;;
    *) echo "$STAGING_DIR/linux-$1" ;;
  esac
}

fetch_restate() {
  local p="$1"
  [[ "$PRODUCT" == "agent" ]] || return 0
  local pattern; pattern=$(_restate_pattern "$p")
  [[ -n "$pattern" ]] || return 0
  local dir; dir="$(_platform_dir "$p")/restate"
  mkdir -p "$dir"
  local release; release=$(_gh_api "https://api.github.com/repos/bceverly/restate/releases/latest") \
    || { warn "[$p] restate: the release list could not be read; no restate on this platform's media"; return 0; }
  local sums="$dir/SHA256SUMS"
  local sums_url; sums_url=$(jq -r '.assets[] | select(.name == "SHA256SUMS") | .browser_download_url' <<<"$release")
  [[ -n "$sums_url" ]] && curl -fsSL -o "$sums" "$sums_url" \
    || { warn "[$p] restate: no SHA256SUMS in its release; no restate on this platform's media"; return 0; }
  local name url kept=0
  while IFS=$'\t' read -r name url; do
    [[ -n "$name" ]] || continue
    curl -fsSL -o "$dir/$name" "$url" || { warn "[$p] restate: $name did not download"; continue; }
    if ! (cd "$dir" && grep -E "[ *]\\.?/?${name}\$" SHA256SUMS | sed 's|\./||' | sha256sum -c --status -); then
      warn "[$p] restate: $name does not match SHA256SUMS -- left out"
      rm -f "$dir/$name"
      continue
    fi
    kept=$((kept + 1))
  done < <(jq -r --arg re "$pattern" \
      '.assets[] | select(.name | test("^restate(-proxy|-doc)?-")) | select(.name | test($re)) | [.name, .browser_download_url] | @tsv' \
      <<<"$release")
  if (( kept == 0 )); then
    warn "[$p] restate: its release has no package for this platform"
    rm -rf "$dir"
  else
    log "[$p] restate: $kept package(s) for air-gapped backups"
    _manifest restate "$p" "$kept package(s)"
  fi
}

build_one() {
  local p="$1"
  fetch_restate "$p"
  fetch_sysmanage_nginx "$p"
  fetch_cross_standins "$p"
  case "$p" in
    ubuntu-*)   build_ubuntu_like "$p" ;;
    debian-*)   build_debian_like "$p" ;;
    fedora-*)   build_fedora "$p" ;;
    rhel-*)     build_rhel "$p" ;;
    opensuse-*) build_opensuse "$p" ;;
    alpine-*)   build_alpine "$p" ;;
    windows)    build_windows ;;
    macos)      build_macos ;;
    freebsd)    build_freebsd ;;
    netbsd)     build_netbsd ;;
    openbsd)    build_openbsd ;;
    *) warn "unknown platform key: $p -- skipping" ;;
  esac
  _is_linux_platform "$p" && _manifest_linux "$p"
  return 0
}

# MANIFEST.txt lines for a Linux platform, from what its builder staged.
_manifest_linux() {
  local p="$1" dir; dir="$(_platform_dir "$p")"
  [[ -f "$dir/install.sh" ]] || return 0
  local f
  for f in "$dir"/*.deb "$dir"/*.rpm "$dir"/*.apk; do
    [[ -f "$f" ]] && _manifest release-packages "$p" "$(basename "$f")"
  done
  local deps
  for deps in apt-deps rpm-deps apk-deps; do
    [[ -d "$dir/$deps" ]] && _manifest os-dependencies "$p" "$deps/ ($(ls "$dir/$deps" | wc -l) files)"
  done
  [[ -d "$dir/wheels" ]] && _manifest python-wheels "$p" "wheels/ ($(ls "$dir/wheels" | wc -l) files)"
  [[ -d "$dir/python" ]] && _manifest server-python "$p" "python/"
  [[ -f "$dir/apt-deps/sysmanage-agent-python_amd64.deb" ]] \
    && _manifest agent-python-deb "$p" "apt-deps/sysmanage-agent-python_amd64.deb"
  return 0
}

# The product's release (latest, or RELEASE_TAG), read once; the containers
# get it as /release.json.
[[ -z "${RELEASE_TAG:-}" || "$RELEASE_TAG" =~ ^v?[0-9]+([.][0-9]+){1,3}$ ]] \
  || die "RELEASE_TAG must look like v3.16.1.49 (got: $RELEASE_TAG)"
RELEASE_JSON="$GH_API_CACHE/release.json"
_gh_api "$(_release_api_url)" > "$RELEASE_JSON" \
  || die "could not read the $(_gh_owner_repo) release ${RELEASE_TAG:-latest} from GitHub (rate limit? set GITHUB_TOKEN)"
log "Release   : $(jq -r '.tag_name' "$RELEASE_JSON") of $(_gh_owner_repo), published $(jq -r '.published_at // "?"' "$RELEASE_JSON")"
# Its signed checksum lists, verified before anything is taken from it; the
# containers check what they download against them
# (scripts/airgap_release_check.sh).
_release_pq_ok "$(cat "$RELEASE_JSON")" \
  || die "the $(_gh_owner_repo) release's signed checksum lists did not verify -- nothing is taken from it"
RELEASE_SUMS="$(_release_signed_list "$(cat "$RELEASE_JSON")")"
[[ -f "$RELEASE_SUMS" ]] || : > "$RELEASE_SUMS"
RELEASE_CHECK_MOUNTS=(
  -v "${SCRIPT_DIR}/airgap_release_check.sh:/release-check/airgap_release_check.sh:ro"
  -v "$RELEASE_SUMS:/release-check/sha512sums.txt:ro"
)

# MANIFEST.txt starts empty for this build (STAGING_DIR may be reused).
mkdir -p "$STAGING_DIR"
: > "$STAGING_DIR/MANIFEST.txt"
rm -f "$STAGING_DIR/SIGNATURE-FAILURES.txt"

# Run all platforms (serial or parallel based on $PARALLEL).
if [[ "$PARALLEL" -le 1 ]]; then
  for p in $PLATFORMS; do
    build_one "$p"
  done
else
  log "Running $PARALLEL platforms in parallel"
  pids=()
  for p in $PLATFORMS; do
    build_one "$p" &
    pids+=($!)
    if (( ${#pids[@]} >= PARALLEL )); then
      wait -n
      # Drop completed pids -- best-effort, bash doesn't tell us which.
      pids=($(jobs -rp))
    fi
  done
  wait
fi

# ---------------------------------------------------------------------------
# Drop dispatcher install.sh at staging root + build the ISO
# ---------------------------------------------------------------------------

cp "$DISPATCHER_SH" "$STAGING_DIR/install.sh"
chmod +x "$STAGING_DIR/install.sh"

# Per-platform result summary.  A bundle that silently drops platforms
# is worse than a failed build: it installs fine on the platforms that
# DID make it and mysteriously fails offline on the ones that didn't.
# But the two failure classes are NOT equal:
#   * Linux platforms (ubuntu/debian/fedora/rhel/opensuse/alpine) carry
#     the .deb/.rpm + wheel dependency closures -- a Linux failure means
#     a genuinely broken bundle, so it's FATAL (this is the OOM/silent-
#     hollow-bundle case we're guarding against).
#   * Release-asset platforms (windows/macos/*bsd) just fetch a prebuilt
#     installer from GitHub Releases; one being absent is expected (e.g.
#     the server product ships no Windows installer) and is a WARNING,
#     not a build failure.
_built=(); _failed_linux=(); _failed_asset=()
for p in $PLATFORMS; do
  if [[ -f "$STAGING_DIR/$(_outdir_for_platform "$p")/install.sh" ]]; then
    _built+=("$p")
  elif _is_linux_platform "$p"; then
    _failed_linux+=("$p")
  else
    _failed_asset+=("$p")
  fi
done

log "============================================================"
log "Bundle platform summary for '$PRODUCT':"
log "  succeeded     (${#_built[@]}): ${_built[*]:-none}"
(( ${#_failed_linux[@]} )) \
  && warn "  FAILED Linux  (${#_failed_linux[@]}): ${_failed_linux[*]}  <-- missing dependency closures"
(( ${#_failed_asset[@]} )) \
  && warn "  no installer  (${#_failed_asset[@]}): ${_failed_asset[*]}  (not published for this product -- skipped)"
{ (( ${#_failed_linux[@]} )) || (( ${#_failed_asset[@]} )); } && [[ -d "$BUNDLE_LOG_DIR" ]] \
  && warn "  failure logs: $BUNDLE_LOG_DIR/<platform>.log"
log "============================================================"

if [[ -s "$STAGING_DIR/SIGNATURE-FAILURES.txt" ]]; then
  die "files that must be signed (or pinned) failed their check -- no ISO built:
$(cat "$STAGING_DIR/SIGNATURE-FAILURES.txt")"
fi
if (( ${#_built[@]} == 0 )); then
  die "no platforms produced output -- every builder failed or stubbed (logs: $BUNDLE_LOG_DIR)"
fi
if (( ${#_failed_linux[@]} )) && [[ "$ALLOW_PARTIAL_BUNDLE" != "1" ]]; then
  die "${#_failed_linux[@]} Linux platform(s) failed -- the ISO would be missing their dependency closures and fail to install offline.
Fix the failures above (see $BUNDLE_LOG_DIR), or set ALLOW_PARTIAL_BUNDLE=1 to ship a partial bundle on purpose."
fi

PLATFORMS_BUILT=${#_built[@]}
log "Platforms staged: $PLATFORMS_BUILT"
log "Staging tree size: $(du -sh "$STAGING_DIR" | cut -f1)"

# README at root, links to dispatcher.
cat > "$STAGING_DIR/README.txt" <<EOF
SysManage ${PRODUCT} -- air-gap install bundle (multi-OS)
=========================================================

Built : $(date -u +'%Y-%m-%dT%H:%M:%SZ')
Size  : $(du -sh "$STAGING_DIR" | cut -f1)

Install on the air-gapped host:

  sudo mount -o loop sysmanage-${PRODUCT}-bundle.iso /mnt
  # or if the ISO is on physical media:
  sudo mount /dev/sr0 /mnt
  sudo /mnt/install.sh

That dispatcher detects the host OS and runs the right platform's
installer from the appropriate subdirectory.

MANIFEST.txt lists every item on this media (item, platform, file).

Platforms included in this bundle (one subdirectory each):

$(cd "$STAGING_DIR" && ls -d */ 2>/dev/null | sed 's|/||' | sed 's/^/  /')
EOF

# Build the ISO.
if [[ -e "$ISO_PATH" ]]; then
  rm -f "$ISO_PATH" 2>/dev/null || true
fi
log "Building ISO with xorrisofs"
xorrisofs -quiet -o "$ISO_PATH" -V "$ISO_LABEL" -r -J "$STAGING_DIR"

log "Done."
log "ISO : $ISO_PATH ($(du -h "$ISO_PATH" | cut -f1))"
