#!/usr/bin/env bash
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# airgap_authenticode.sh -- check the Authenticode signature of a Windows
# file the air-gap media carry, on the (Linux) build host, with osslsigncode.
#
# buildAirGapBundle.sh sources this file.  As a command:
#   scripts/airgap_authenticode.sh check-tool
#   scripts/airgap_authenticode.sh verify FILE "Signer Organization"
#
# A file passes only when osslsigncode verifies its signature AND its
# time-stamp against the roots in scripts/airgap-authenticode-roots.pem
# (not the build host's CA bundle), and the signing certificate's
# organization (O=) is exactly the one named: a valid signature by some
# other DigiCert customer is still refused.  Revocation is checked too
# (osslsigncode fetches the CRL the certificate names).
#
# Which files must be signed, and by whom (the build fails otherwise):
#   vc_redist.<arch>.exe                  Microsoft Corporation
#   PostgreSQL's pgsql\bin and pgsql\lib  EnterpriseDB Corporation
#     .exe / .dll (the EDB binaries zip)
# nginx.exe, bao.exe, our MSIs and the Python inside them carry no
# signature upstream; they are held to pinned digests instead.

# The osslsigncode the build requires (at least): Ubuntu 26.04's package.
# scripts/install-osslsigncode.sh installs it, from source (hash-pinned)
# where the distribution's is older.
OSSLSIGNCODE_VERSION="2.13"
AUTHENTICODE_ROOTS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/airgap-authenticode-roots.pem"

# 0 when osslsigncode is installed at OSSLSIGNCODE_VERSION or newer; prints
# what to do and returns 1 otherwise.
authenticode_check_tool() {
  local have
  have=$(osslsigncode --version 2>/dev/null | sed -n 's/^osslsigncode \([0-9][0-9.]*\).*/\1/p' | head -1) || have=""
  if [[ -z "$have" ]]; then
    printf '%s\n' "osslsigncode is not installed.  The Windows part of the media cannot be built" \
      "without it: it checks the signatures of the Visual C++ runtime and PostgreSQL." \
      "To fix it:" \
      "  1. Run: scripts/install-osslsigncode.sh" \
      "  2. Run this build again." >&2
    return 1
  fi
  if [[ "$(printf '%s\n%s\n' "$OSSLSIGNCODE_VERSION" "$have" | sort -V | head -1)" != "$OSSLSIGNCODE_VERSION" ]]; then
    printf '%s\n' "osslsigncode $have is older than $OSSLSIGNCODE_VERSION, the version this build requires." \
      "To fix it:" \
      "  1. Run: scripts/install-osslsigncode.sh" \
      "  2. Run this build again." >&2
    return 1
  fi
  return 0
}

# The organization (O=) of the signing certificate in osslsigncode's report
# on stdin: the first Subject after "Signer's certificate:".
_authenticode_signer_org() {
  awk '
    /^Signer.s certificate:/ { want = 1; next }
    want && /Subject:/ {
      sub(/^[[:space:]]*Subject:[[:space:]]*/, "")
      n = split($0, part, /,/)
      for (i = 1; i <= n; i++) if (part[i] ~ /^O=/) { print substr(part[i], 3); exit }
      exit
    }'
}

# 0 when FILE ($1) is validly signed by organization $2; says why and
# returns 1 otherwise.
authenticode_verify() {
  local file="$1" org="$2" report status got
  report=$(osslsigncode verify -CAfile "$AUTHENTICODE_ROOTS" -TSA-CAfile "$AUTHENTICODE_ROOTS" \
    -in "$file" 2>&1) && status=0 || status=$?
  if [[ $status -ne 0 ]] || ! grep -q '^Signature verification: ok' <<<"$report"; then
    printf '%s\n' "$(basename "$file"): no valid Authenticode signature (osslsigncode exit $status):" >&2
    grep -E 'No signature|verification|Failed|Error' <<<"$report" | head -5 >&2
    return 1
  fi
  got=$(_authenticode_signer_org <<<"$report")
  if [[ "$got" != "$org" ]]; then
    printf '%s\n' "$(basename "$file"): signed by '${got:-nobody}', not by '$org'" >&2
    return 1
  fi
  return 0
}

# Every .exe and .dll under the directories given after $1 (the
# organization), checked four at a time; 0 only when all of them pass.
authenticode_verify_tree() {
  local org="$1"; shift
  local list bad
  list=$(find "$@" -type f \( -iname '*.exe' -o -iname '*.dll' \) | sort)
  [[ -n "$list" ]] || { printf '%s\n' "no .exe or .dll under $*" >&2; return 1; }
  export -f authenticode_verify _authenticode_signer_org
  export AUTHENTICODE_ROOTS
  # shellcheck disable=SC2016  # expanded by the inner bash, not here
  bad=$(tr '\n' '\0' <<<"$list" | xargs -0 -P 4 -I{} bash -c \
    'authenticode_verify "$1" "$2" || echo FAILED' _ {} "$org" 2>&1 | grep -c FAILED || true)
  if [[ "$bad" != 0 ]]; then
    printf '%s\n' "$bad of $(wc -l <<<"$list") files under $* are not validly signed by $org" >&2
    return 1
  fi
  return 0
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  case "${1:-}" in
    check-tool) authenticode_check_tool ;;
    verify)
      [[ $# -eq 3 ]] || { echo "usage: $0 verify FILE ORGANIZATION" >&2; exit 2; }
      authenticode_check_tool && authenticode_verify "$2" "$3" && echo "$(basename "$2"): signed by $3"
      ;;
    *) echo "usage: $0 check-tool | verify FILE ORGANIZATION" >&2; exit 2 ;;
  esac
fi
