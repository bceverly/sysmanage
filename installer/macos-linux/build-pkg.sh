#!/usr/bin/env bash
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Build the server's two macOS packages on Linux (sysmanage-VERSION-macos.pkg
# and sysmanage-canary-VERSION-macos.pkg): `make installer-macos`, unchanged,
# with installer/macos-linux/bin (pkgbuild and productbuild implemented by
# flatpkg.py) first on PATH, then, optionally, Developer ID signing and
# notarization with rcodesign (sign-linux.sh).  The agent's twin is
# sysmanage-agent/installer/macos-linux/build-pkg.sh; everything else in this
# folder is the same file in both repositories (scripts/sync_cross_tooling.py).
#
#   build-pkg.sh VERSION [--sign] [--notarize]
#
#   --sign      codesign every Mach-O of the payloads before pkgbuild (there
#               are none today), then sign each .pkg (Developer ID
#               Installer), then check both.
#   --notarize  also submit to Apple's notary service and staple (needs --sign).
#
# The payloads hold no code compiled for the Mac: the server is Python and
# the prebuilt web UI (FRONTEND_PREBUILT=1, the release's build-frontend
# artifact), and the postinstall installs the pinned Python
# (installer/python/install-python-macos.sh) and the hash-pinned wheels on
# the Mac.  So no Apple SDK or Xcode is involved.  What the Mac job makes
# besides the packages (the signed Full Disk Access profile, sysmanage-nginx
# for macOS) is not made here.
#
# The release builds both packages with this on every tag and ships them only
# when no Mac-built package settled in time (build-and-release.yml
# build-macos-pkg-linux): a Mac-built package always wins.

set -euo pipefail
umask 022

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
VERSION="${1:?usage: build-pkg.sh VERSION [--sign] [--notarize]}"
shift
SIGN=false
NOTARIZE=false
for arg in "$@"; do
    case "$arg" in
        --sign) SIGN=true ;;
        --notarize) NOTARIZE=true ;;
        *) echo "build-pkg.sh: unknown option $arg" >&2; exit 2 ;;
    esac
done
if $NOTARIZE && ! $SIGN; then echo "build-pkg.sh: --notarize needs --sign" >&2; exit 2; fi

# rcodesign and mkbom: pinned by digest in tools.sh (bundled-components.yaml
# build_tools rcodesign, bomutils); `bash tools.sh DIR` prints the folder to
# pass as MACPKG_TOOLS_BIN.  Otherwise they must already be on PATH.
export PATH="$HERE/bin:${MACPKG_TOOLS_BIN:+$MACPKG_TOOLS_BIN:}$PATH"
command -v mkbom >/dev/null || { echo "build-pkg.sh: mkbom (bomutils) is not on PATH (set MACPKG_TOOLS_BIN)" >&2; exit 1; }
if $SIGN; then command -v rcodesign >/dev/null || { echo "build-pkg.sh: rcodesign is not on PATH (set MACPKG_TOOLS_BIN)" >&2; exit 1; }; fi
export VERSION
# Reproducible timestamps: the caller's SOURCE_DATE_EPOCH (CI: the commit
# time), else now.
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH:-$(date +%s)}"
# scripts/macos-sign.sh payload (called by the Makefile) must only list.
unset MACOS_CODESIGN_IDENTITY
if $SIGN; then
    # flatpkg.py then runs sign-linux.sh payload (beside it) on each payload.
    export FLATPKG_SIGN_PAYLOAD=1
else
    unset FLATPKG_SIGN_PAYLOAD
fi

SECRETS="APPLE_DEVID_APP_P12 APPLE_DEVID_INSTALLER_P12 APPLE_P12_PASSWORD APPLE_NOTARY_KEY_P8 APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER_ID"
KEYS=""
cleanup() { [ -z "$KEYS" ] || rm -rf "$KEYS"; }
trap cleanup EXIT
if $SIGN && [ -z "${MACPKG_APP_P12:-}" ]; then
    # The identities go to a mode-700 folder (deleted on exit) BEFORE the
    # build, so `make installer-macos` and everything it runs (pip, rsync,
    # the SBOM tool) never see a secret in its environment.
    KEYS="$(umask 077; mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/macpkg-keys.XXXXXX")"
    for name in APPLE_DEVID_APP_P12 APPLE_DEVID_INSTALLER_P12 APPLE_P12_PASSWORD; do
        [ -n "${!name:-}" ] || { echo "build-pkg.sh: $name is not set" >&2; exit 1; }
    done
    b64() { python3 -I -c 'import base64, sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.read()))'; }
    (umask 077
     printf '%s' "$APPLE_DEVID_APP_P12" | b64 > "$KEYS/app.p12"
     printf '%s' "$APPLE_DEVID_INSTALLER_P12" | b64 > "$KEYS/installer.p12"
     printf '%s' "$APPLE_P12_PASSWORD" > "$KEYS/p12.pass")
    export MACPKG_APP_P12="$KEYS/app.p12" MACPKG_INSTALLER_P12="$KEYS/installer.p12" MACPKG_P12_PASSWORD_FILE="$KEYS/p12.pass"
fi

cd "$ROOT"
unset_args=()
for name in $SECRETS; do unset_args+=(-u "$name"); done
# installer-macos builds the canary package too (installer-macos-canary).
env "${unset_args[@]}" make installer-macos
PKGS=("installer/dist/sysmanage-$VERSION-macos.pkg" "installer/dist/sysmanage-canary-$VERSION-macos.pkg")
for pkg in "${PKGS[@]}"; do
    [ -f "$pkg" ] || { echo "build-pkg.sh: $pkg was not built" >&2; exit 1; }
done

if $SIGN; then
    bash "$HERE/sign-linux.sh" pkg "${PKGS[@]}"
    # Every signature checked BEFORE Apple sees the packages (the agent's
    # first CI run with the real certificates came back from the notary as
    # "signature invalid" with no cause named; this check names it).
    bash "$HERE/sign-linux.sh" check "${PKGS[@]}"
fi
if $NOTARIZE; then
    bash "$HERE/sign-linux.sh" notarize "${PKGS[@]}"
fi
if $SIGN; then
    bash "$HERE/sign-linux.sh" check "${PKGS[@]}"
fi
# Both digests, in the "<hash>  <file>" form the Mac job writes (shasum -a).
for pkg in "${PKGS[@]}"; do
    (cd installer/dist && sha256sum "$(basename "$pkg")" > "$(basename "$pkg").sha256" \
        && sha512sum "$(basename "$pkg")" > "$(basename "$pkg").sha512")
    echo "Built $pkg"
done
