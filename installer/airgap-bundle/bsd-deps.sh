#!/bin/sh
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

# bsd-deps.sh -- sourced by the air-gap ISO's FreeBSD / NetBSD / OpenBSD
# install.sh.  Installs, with no network, the operating-system packages ours
# depend on from deps/<key>/, which scripts/airgap_bsd_deps.py resolved from
# the operating system's own repository when the ISO was built:
#
#   deps/<key>/ORDER   "<name> <file> auto|manual", dependencies first
#   deps/<key>/bootstrap/pkg.pkg(.sig)   FreeBSD: pkg(8) for the bootstrapper
#
# <key> is <major>-<arch> (FreeBSD, NetBSD) or <release without dot>-<arch>
# (OpenBSD).  The tools' own checks stay on: FreeBSD's bootstrapper verifies
# pkg.pkg.sig against the base system's trusted keys, and OpenBSD's pkg_add
# verifies each package's signature against /etc/signify.  NetBSD's binary
# packages are not signed upstream; the ISO build checked them against the
# repository's SHA512 list; SysManage's own NetBSD packages are signed, and
# pkg_add requires that signature where the host trusts the certificate
# (bsd_netbsd_verify_conf).  Where there is no repository we can use, ORDER
# names the cross-built stand-ins on the media instead (cross/ and
# sysmanage-nginx/, checked against the release's own .sha256 files).
#
# POSIX sh.  Uses $SUDO from the caller.

# NetBSD's PATH for a non-root user has no sbin.
BSD_DEPS_PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/pkg/sbin:/usr/pkg/bin

bsd_deps_key() {  # OS MAJOR NODOT ARCH
  case "$1" in
    openbsd) echo "$3-$4" ;;
    *)       echo "$2-$4" ;;
  esac
}

_bsd_installed_as() {  # OS NAME
  case "$1" in
    freebsd) pkg info -e "$2" ;;
    netbsd)  pkg_info -qe "${2%-*}-[0-9]*" ;;
    openbsd) pkg_info -qe "$2" ;;
  esac
}

# Where the OS repository cannot be used (FreeBSD riscv64 / powerpc64le,
# NetBSD riscv64) the media carry cross-built stand-ins for sudo and the
# PostgreSQL server, named sysmanage-<the OS package>; each conflicts with
# the OS package, so one already installed (from a local mirror, say) is
# kept and the stand-in skipped.
_bsd_installed() {  # OS NAME
  _bsd_installed_as "$1" "$2" && return 0
  case "$2" in
    sysmanage-sudo-*|sysmanage-postgresql*-server*) _bsd_installed_as "$1" "${2#sysmanage-}" ;;
    *) return 1 ;;
  esac
}

# SysManage's NetBSD packages (the agent, the server and the stand-ins
# sysmanage-nginx, -sudo, -postgresqlNN-server) carry pkg_install's X.509
# signature.  A host whose owner trusts the certificate (SYSMANAGE_PKG_CERT,
# see the agent install docs) has pkg_add require it on those packages: this
# prints a pkg_install.conf for `pkg_add -C`, the host's own settings plus
# the two that require it.  Nothing for other packages or without the
# certificate (installed as before); the caller removes the file.
SYSMANAGE_PKG_CERT="${SYSMANAGE_PKG_CERT:-/etc/sysmanage-pkg.crt}"
bsd_netbsd_verify_conf() {  # FILE
  case "$(basename "$1")" in sysmanage-*) ;; *) return 0 ;; esac
  [ -f "$SYSMANAGE_PKG_CERT" ] || return 0
  _vconf="$(mktemp "${TMPDIR:-/tmp}/sysmanage-pkg_install.XXXXXX")"
  if [ -f "${SYSMANAGE_HOST_PKG_CONF:-/etc/pkg_install.conf}" ]; then
    grep -v -e '^VERIFIED_INSTALLATION=' -e '^CERTIFICATE_ANCHOR_PKGS=' \
      "${SYSMANAGE_HOST_PKG_CONF:-/etc/pkg_install.conf}" > "$_vconf" || true
  fi
  printf 'VERIFIED_INSTALLATION=always\nCERTIFICATE_ANCHOR_PKGS=%s\n' "$SYSMANAGE_PKG_CERT" >> "$_vconf"
  echo "$_vconf"
}

_bsd_add() {  # OS DIR FILE auto|manual
  _flag=""
  case "$1" in
    freebsd)
      [ "$4" = auto ] && _flag=-A
      $SUDO env PATH="$BSD_DEPS_PATH" ASSUME_ALWAYS_YES=yes pkg add $_flag "$2/$3" ;;
    netbsd)
      [ "$4" = auto ] && _flag=-A
      _conf="$(bsd_netbsd_verify_conf "$3")"
      _rc=0
      $SUDO env PATH="$BSD_DEPS_PATH" PKG_PATH="$2" pkg_add ${_conf:+-C "$_conf"} $_flag "$2/$3" || _rc=$?
      [ -z "$_conf" ] || rm -f "$_conf"
      return "$_rc" ;;
    openbsd)
      [ "$4" = auto ] && _flag=-a
      $SUDO env PATH="$BSD_DEPS_PATH" PKG_PATH="$2/" pkg_add -I $_flag "$2/$3" ;;
  esac
}

# FreeBSD without pkg(8) yet: the base bootstrapper installs it from the
# media (checking its signature) instead of fetching it.
_bsd_bootstrap_pkg() {  # DIR
  if ! pkg -N >/dev/null 2>&1 && [ -f "$1/bootstrap/pkg.pkg" ]; then
    echo "Bootstrapping pkg(8) from the media"
    $SUDO env PATH="$BSD_DEPS_PATH" ASSUME_ALWAYS_YES=yes pkg add "$1/bootstrap/pkg.pkg"
  fi
}

bsd_install_deps() {  # OS KEY
  _dir="$(pwd)/deps/$2"
  PATH="$BSD_DEPS_PATH:$PATH"
  export PATH
  if [ ! -f "$_dir/ORDER" ]; then
    echo "This media has no operating-system packages for $2; the ones ours need must already be installed."
    return 0
  fi
  [ "$1" = freebsd ] && _bsd_bootstrap_pkg "$_dir"
  echo "Installing operating-system packages from deps/$2/"
  while read -r _name _file _kind; do
    [ -n "$_name" ] || continue
    if _bsd_installed "$1" "$_name" </dev/null >/dev/null 2>&1; then
      continue
    fi
    echo "  $_name"
    _bsd_add "$1" "$_dir" "$_file" "$_kind" </dev/null || {
      echo "ERROR: $_name did not install from deps/$2/$_file" >&2
      return 1
    }
  done < "$_dir/ORDER"
}
