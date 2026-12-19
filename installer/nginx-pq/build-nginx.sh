#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Build sysmanage-nginx (ROADMAP 28.18, decided 2026-12-02/09): nginx with
# OpenSSL 3.5, PCRE2 and zlib linked in statically, for the operating systems
# whose own nginx links an older OpenSSL and so cannot offer post-quantum key
# exchange (X25519MLKEM768).  Packaged separately from the server, per
# processor; the server's installer uses it where it is installed.
#
#   build-nginx.sh OUT.tar.gz
#
# Paths follow the OS (overridable in the environment):
#   NGINX_PREFIX  the binary, mime.types and the build record
#                 Linux /usr/lib/sysmanage-nginx, FreeBSD /usr/local/lib/...,
#                 NetBSD /usr/pkg/lib/..., OpenBSD and macOS /usr/local/lib/...
#   NGINX_LOGS    /var/log/sysmanage-nginx
#   NGINX_STATE   its temporary files: /var/lib/sysmanage-nginx (Linux),
#                 /var/db/sysmanage-nginx (BSDs, macOS)
# The configuration is not built in: the service runs
# `nginx -c <its nginx.conf>`, which the package provides.
#
# Runs as root in a disposable container or VM of the OLDEST release the
# binary is for (a binary runs on later releases of its C library, not
# earlier ones), installing build tools with the OS's package manager unless
# NGINX_NO_TOOLS=1.  Sources are the ones pinned in `pins` (and OpenSSL in
# ../bsd-python/pins), each refused unless its SHA-256 matches.  It fails
# unless the binary links nothing but the C library, `nginx -V` reports
# OpenSSL 3.5, and a live nginx negotiates X25519MLKEM768 with a post-quantum
# client while still admitting a classical one (SysManage enforces its
# requirement after the handshake, from $ssl_curve).  The prefix, with a
# record of what went into it (SYSMANAGE-NGINX), is written to OUT.tar.gz as
# an absolute-path archive rooted at /.

set -eu

[ $# -eq 1 ] || { echo "usage: $0 OUT.tar.gz" >&2; exit 2; }
OUT=$1
case "$OUT" in /*) ;; *) OUT=$(pwd)/$OUT ;; esac
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=installer/nginx-pq/pins
. "$HERE/pins"
# OpenSSL: the one pin the private Python uses too.
# shellcheck source=installer/bsd-python/pins
. "$HERE/../bsd-python/pins"

PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin:/usr/pkg/sbin:/usr/pkg/bin
export PATH

OS=$(uname -s)
tools() { [ "${NGINX_NO_TOOLS:-0}" = 1 ] || "$@"; }
case "$OS" in
	Linux)
		PREFIX=${NGINX_PREFIX:-/usr/lib/sysmanage-nginx}
		STATE=${NGINX_STATE:-/var/lib/sysmanage-nginx}
		if command -v apt-get >/dev/null 2>&1; then
			tools env DEBIAN_FRONTEND=noninteractive apt-get update -q
			tools env DEBIAN_FRONTEND=noninteractive apt-get install -y -q \
				build-essential perl curl ca-certificates binutils
		elif command -v dnf >/dev/null 2>&1; then
			tools dnf install -y -q gcc make perl-core curl binutils tar gzip findutils
		elif command -v zypper >/dev/null 2>&1; then
			tools zypper -n install gcc make perl curl binutils tar gzip
		elif command -v apk >/dev/null 2>&1; then
			tools apk add --no-cache build-base perl curl linux-headers binutils
		fi
		JOBS=$(nproc)
		# Hardened as the distributions build theirs.
		CC_OPT="-O2 -fstack-protector-strong -D_FORTIFY_SOURCE=2 -fPIE"
		LD_OPT="-pie -Wl,-z,relro -Wl,-z,now"
		# Only the C library (glibc's split-out parts, or musl).
		ALLOWED="libc.so.6 libpthread.so.0 libdl.so.2 libm.so.6 librt.so.1 ld-linux-x86-64.so.2 ld-linux-aarch64.so.1 ld-linux-riscv64-lp64d.so.1 ld64.so.2 ld64.so.1 libc.musl-x86_64.so.1 libc.musl-aarch64.so.1 libc.musl-riscv64.so.1 libc.musl-ppc64le.so.1 libc.musl-s390x.so.1" ;;
	FreeBSD)
		PREFIX=${NGINX_PREFIX:-/usr/local/lib/sysmanage-nginx}
		STATE=${NGINX_STATE:-/var/db/sysmanage-nginx}
		tools pkg install -y curl gmake perl5
		JOBS=$(sysctl -n hw.ncpu)
		CC_OPT="-O2 -fstack-protector-strong -fPIE"
		LD_OPT="-pie -Wl,-z,relro -Wl,-z,now"
		ALLOWED="libc.so.7 libthr.so.3 libm.so.5 libcrypt.so.5" ;;
	NetBSD)
		PREFIX=${NGINX_PREFIX:-/usr/pkg/lib/sysmanage-nginx}
		STATE=${NGINX_STATE:-/var/db/sysmanage-nginx}
		tools pkgin -y install curl gmake perl
		JOBS=$(sysctl -n hw.ncpu)
		CC_OPT="-O2 -fstack-protector-strong -fPIE"
		LD_OPT="-pie -Wl,-z,relro -Wl,-z,now"
		ALLOWED="libc.so.12 libpthread.so.1 libm.so.0 libcrypt.so.1" ;;
	OpenBSD)
		# OpenBSD's own nginx links LibreSSL, whose $ssl_curve is empty for
		# every group, and chroots its workers to /var/www, where they never
		# see the post-quantum flag (lab, OpenBSD 8.0, 2026-12-10).  This one
		# links OpenSSL 3.5 and does not chroot.  Built per release: OpenBSD
		# keeps no library ABI across releases.
		PREFIX=${NGINX_PREFIX:-/usr/local/lib/sysmanage-nginx}
		STATE=${NGINX_STATE:-/var/db/sysmanage-nginx}
		tools pkg_add -I curl gmake
		JOBS=$(sysctl -n hw.ncpu)
		CC_OPT="-O2 -fstack-protector-strong -fPIE"
		LD_OPT="-pie -Wl,-z,relro -Wl,-z,now"
		# Base libraries carry their release's version (libc.so.104.0 on 8.0).
		ALLOWED="libc.so.* libpthread.so.* libm.so.*" ;;
	Darwin)
		PREFIX=${NGINX_PREFIX:-/usr/local/lib/sysmanage-nginx}
		STATE=${NGINX_STATE:-/var/db/sysmanage-nginx}
		JOBS=$(sysctl -n hw.ncpu)
		CC_OPT="-O2 -fstack-protector-strong"
		LD_OPT=""
		ALLOWED="/usr/lib/libSystem.B.dylib" ;;
	*)
		echo "build-nginx.sh: $OS is not a target" >&2
		exit 2 ;;
esac
LOGS=${NGINX_LOGS:-/var/log/sysmanage-nginx}
# Into an empty prefix only: building over an earlier tree would mix in
# whatever it held.
if [ -e "$PREFIX" ]; then
	echo "build-nginx.sh: $PREFIX already exists; use a fresh machine or remove it first" >&2
	exit 2
fi
MAKE="make"
command -v gmake >/dev/null 2>&1 && MAKE=gmake

# TMPDIR where /tmp is small (an OpenBSD lab VM's is under 1 GB).
WORK=$(mktemp -d "${TMPDIR:-/tmp}/sm-nginx.XXXXXX")
mkdir -p "$WORK/src"
# zlib's Makefile runs `make` by name.  On the BSDs that is BSD make, which
# refuses the jobserver flags gmake hands down ("illegal argument to -j"):
# FreeBSD 14.4 and NetBSD 10.1, 2026-12-09.  There `make` is gmake too.
if [ "$MAKE" = gmake ] && [ "$OS" != Linux ]; then
	mkdir -p "$WORK/bin"
	printf '#!/bin/sh\nexec gmake "$@"\n' > "$WORK/bin/make"
	chmod 0755 "$WORK/bin/make"
	PATH=$WORK/bin:$PATH
fi
say() { printf '\n==> %s\n' "$*"; }

# Not named sha256: on a system with no sha256sum, that would call itself
# (NetBSD, 2026-12-09).
file_sha256() {
	if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
	elif command -v sha256 >/dev/null 2>&1; then sha256 -q "$1"
	elif command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | cut -d' ' -f1
	else openssl dgst -sha256 -r "$1" | cut -d' ' -f1
	fi
}

# fetch NAME URL SHA256: download into WORK/src, refuse a wrong digest,
# unpack it.  NGINX_SOURCES may name a directory already holding the files
# (a build without network).
fetch() {
	file=$WORK/src/$(basename "$2")
	if [ -n "${NGINX_SOURCES:-}" ] && [ -f "$NGINX_SOURCES/$(basename "$2")" ]; then
		cp "$NGINX_SOURCES/$(basename "$2")" "$file"
	else
		curl -fsSL -o "$file" "$2"
	fi
	got=$(file_sha256 "$file")
	if [ "$got" != "$3" ]; then
		echo "build-nginx.sh: $1 has SHA-256 $got, expected $3" >&2
		# What arrived instead: its size and first bytes (an HTML page from a
		# CDN reads as one at a glance).
		echo "build-nginx.sh: $2 gave $(wc -c < "$file" | tr -d ' ') bytes, starting:" >&2
		dd if="$file" bs=160 count=1 2>/dev/null | tr -c '[:print:]\n' '.' >&2
		echo >&2
		exit 1
	fi
	tar -xzf "$file" -C "$WORK/src"
}

# sources_complete: every file and directory the four archives hold is still
# under WORK/src.  Run before configure, and again when the build fails, so a
# tree that lost files says so plainly instead of failing in OpenSSL's
# Configure ("Something went wrong with .../engines/build.info") or PCRE2's
# config.status ("cannot find input file: `Makefile.in'").
sources_complete() {
	gone=0
	for archive in "$WORK"/src/*.tar.gz; do
		lost=$(tar -tzf "$archive" | while IFS= read -r entry; do
			# Not "case": OpenBSD's ksh misreads a case pattern's ")" inside $( ).
			if [ -z "$entry" ] || [ "$entry" = pax_global_header ]; then continue; fi
			[ -e "$WORK/src/$entry" ] || [ -L "$WORK/src/$entry" ] || printf '%s\n' "$entry"
		done)
		[ -n "$lost" ] || continue
		gone=1
		echo "build-nginx.sh: files from $(basename "$archive") are missing from $WORK/src:" >&2
		printf '%s\n' "$lost" | sed -n '1,10s/^/  /p' >&2
		echo "  ($(printf '%s\n' "$lost" | wc -l | tr -d ' ') in all)" >&2
	done
	[ "$gone" = 0 ] && return 0
	cat >&2 <<EOF
build-nginx.sh: the unpacked sources are incomplete, so nginx cannot be built.
  The archives passed their SHA-256 check, so the files were removed after
  unpacking, most likely by a cleaner of $(dirname "$WORK") (OpenBSD's
  nightly /etc/daily deletes files there not read for 7 days).  To fix it:
  1. Set TMPDIR to a directory nothing cleans.
  2. Run build-nginx.sh again.
EOF
	return 1
}

say "Sources"
fetch nginx "$NGINX_URL" "$NGINX_SHA256"
fetch OpenSSL "$OPENSSL_URL" "$OPENSSL_SHA256"
fetch PCRE2 "$PCRE2_URL" "$PCRE2_SHA256"
fetch zlib "$ZLIB_URL" "$ZLIB_SHA256"
# tar gives each file the archive's time as its access time too: weeks old
# (OpenSSL's) or months (PCRE2's).  OpenBSD's /etc/daily deletes every file
# in /tmp not accessed for 7 days, and it is the likely cause of the
# OpenBSD 8.0 release build losing OpenSSL's engines/ and PCRE2's
# Makefile.in mid-build (v3.16.1.15, 2026-12-19).  Access times of now keep
# them; modification times stay as they are, so autotools sees nothing to
# regenerate.
find "$WORK/src" -exec touch -a {} +
sources_complete || exit 1

say "nginx $NGINX_VERSION with OpenSSL $OPENSSL_VERSION"
cd "$WORK/src/nginx-$NGINX_VERSION"
# Workers run as the account the OS's own nginx uses (www-data, nginx), named
# by the `user` line in the package's nginx.conf: everything SysManage lets
# nginx read (the console, the air-gap repository, the post-quantum flag) is
# already readable by that account.
# What SysManage's configuration uses (installer/nginx/sysmanage-nginx.conf
# .template) and no more: SSL, HTTP/2, the proxy and the default HTTP
# modules.  No basic auth (it would link libcrypt), no mail, no stream.
# The libraries it compiles in are position-independent, as the PIE binary
# needs ("relocation R_X86_64_32S ... can not be used when making a PIE
# object" from PCRE2 otherwise, AlmaLinux 8, 2026-12-09).
# OpenSSL's own directory is inside the prefix, NOT the OS's: there the
# OS's openssl.cnf would apply, and on the Red Hat family that is the crypto
# policy, whose DEFAULT offers no ML-KEM group -- the same trap the agent hit
# on Rocky 9 (2026-12-06).  nginx needs no CA store of the OS's: agent
# certificates are checked against the file its configuration names
# (ssl_client_certificate), and it proxies to the server over loopback.
./configure \
	--prefix="$PREFIX" \
	--sbin-path="$PREFIX/sbin/nginx" \
	--conf-path="$PREFIX/conf/nginx.conf" \
	--error-log-path="$LOGS/error.log" \
	--http-log-path="$LOGS/access.log" \
	--pid-path="$STATE/nginx.pid" \
	--lock-path="$STATE/nginx.lock" \
	--http-client-body-temp-path="$STATE/client_body" \
	--http-proxy-temp-path="$STATE/proxy" \
	--http-fastcgi-temp-path="$STATE/fastcgi" \
	--http-uwsgi-temp-path="$STATE/uwsgi" \
	--http-scgi-temp-path="$STATE/scgi" \
	--with-threads \
	--with-http_ssl_module \
	--with-http_v2_module \
	--with-http_realip_module \
	--without-http_auth_basic_module \
	--without-mail_pop3_module --without-mail_imap_module --without-mail_smtp_module \
	--with-pcre="$WORK/src/pcre2-$PCRE2_VERSION" --with-pcre-jit --with-pcre-opt=-fPIC \
	--with-zlib="$WORK/src/zlib-$ZLIB_VERSION" --with-zlib-opt=-fPIC \
	--with-openssl="$WORK/src/openssl-$OPENSSL_VERSION" \
	--with-openssl-opt="no-shared no-module no-tests no-docs -fPIC --openssldir=$PREFIX/ssl" \
	--with-cc-opt="$CC_OPT" \
	--with-ld-opt="$LD_OPT"
$MAKE -j"$JOBS" || { sources_complete; exit 1; }
$MAKE install
NGINX=$PREFIX/sbin/nginx
# No debug symbols in what ships (16 MB to a few).
strip "$NGINX"
OPENSSL_BIN=$WORK/src/openssl-$OPENSSL_VERSION/.openssl/bin/openssl
# Ours, not the build's: the package supplies the configuration.
rm -f "$PREFIX"/conf/*.default "$PREFIX/conf/nginx.conf"
rm -rf "$PREFIX/html" "$PREFIX/logs"

say "Checks"
BAD=0
"$NGINX" -V 2>&1 | grep -q "built with OpenSSL $OPENSSL_VERSION" || {
	echo "  nginx -V does not report OpenSSL $OPENSSL_VERSION"; BAD=1; }
case "$OS" in
	Darwin) LIBS=$(otool -L "$NGINX" | tail -n +2 | awk '{print $1}') ;;
	*) LIBS=$(readelf -d "$NGINX" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p') ;;
esac
# Each ALLOWED entry is a shell pattern (OpenBSD's carry a version).
allowed() {
	for pat in $ALLOWED; do
		# shellcheck disable=SC2254  # the entry IS the pattern
		case "$1" in $pat) return 0 ;; esac
	done
	return 1
}
set -f
for lib in $LIBS; do
	allowed "$lib" || { echo "  $NGINX needs $lib"; BAD=1; }
done
set +f

# A live nginx: post-quantum for a client that offers it, classical still
# admitted (refused, when an administrator asks, by SysManage after the
# handshake), and $ssl_curve reporting which -- the value SysManage reads.
T=$WORK/live
mkdir -p "$T/state" "$T/logs"
# Its own minimal configuration: OpenSSL's directory is empty (see above).
printf '[req]\ndistinguished_name = dn\n[dn]\n' > "$T/req.cnf"
"$OPENSSL_BIN" req -config "$T/req.cnf" -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 \
	-nodes -days 1 -subj /CN=localhost -keyout "$T/key.pem" -out "$T/cert.pem"
PORT=${NGINX_TEST_PORT:-18443}
cat > "$T/nginx.conf" <<EOF
# The build machine may have no nobody group (nginx's built-in default);
# root's own group, which is wheel on the BSDs.
user root $(id -gn root);
daemon on;
pid $T/state/nginx.pid;
error_log $T/logs/error.log;
events { worker_connections 64; }
http {
    access_log off;
    client_body_temp_path $T/state/body;
    proxy_temp_path $T/state/proxy;
    fastcgi_temp_path $T/state/fastcgi;
    uwsgi_temp_path $T/state/uwsgi;
    scgi_temp_path $T/state/scgi;
    server {
        listen 127.0.0.1:$PORT ssl;
        http2 on;
        ssl_certificate $T/cert.pem;
        ssl_certificate_key $T/key.pem;
        ssl_protocols TLSv1.2 TLSv1.3;
        location / { return 200 "group=\$ssl_curve\n"; }
    }
}
EOF
"$NGINX" -t -c "$T/nginx.conf" -p "$T" 2>&1 | sed 's/^/  /'
"$NGINX" -c "$T/nginx.conf" -p "$T"
sleep 1
ask() {
	printf 'GET / HTTP/1.0\r\nHost: localhost\r\n\r\n' |
		"$OPENSSL_BIN" s_client -quiet -connect "127.0.0.1:$PORT" -groups "$1" 2>/dev/null |
		sed -n 's/^group=//p'
}
PQ=$(ask X25519MLKEM768)
CLASSICAL=$(ask X25519)
"$NGINX" -c "$T/nginx.conf" -p "$T" -s stop || true
printf 'nginx    %s\nopenssl  %s\npq       %s\nclassical %s\n' \
	"$NGINX_VERSION" "$("$NGINX" -V 2>&1 | sed -n 's/^built with //p')" "$PQ" "$CLASSICAL"
[ "$PQ" = X25519MLKEM768 ] || { echo "  post-quantum client got '$PQ'"; BAD=1; }
[ "$CLASSICAL" = X25519 ] || { echo "  classical client got '$CLASSICAL'"; BAD=1; }
[ "$BAD" = 0 ] || { echo "build-nginx.sh: checks failed" >&2; exit 1; }

say "Archive"
cat > "$PREFIX/SYSMANAGE-NGINX" <<EOF
nginx $NGINX_VERSION $NGINX_SHA256
openssl $OPENSSL_VERSION $OPENSSL_SHA256
pcre2 $PCRE2_VERSION $PCRE2_SHA256
zlib $ZLIB_VERSION $ZLIB_SHA256
os $OS $(uname -r) $(uname -m)
logs $LOGS
state $STATE
EOF
mkdir -p "$(dirname "$OUT")"
(cd / && tar -czf "$OUT" "${PREFIX#/}")
du -sh "$PREFIX" "$OUT"
rm -rf "$WORK"
