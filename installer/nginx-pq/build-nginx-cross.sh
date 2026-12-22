#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Cross-build sysmanage-nginx on Linux for the BSD processors that have no
# nginx package to depend on (decided 2026-12-22: cross-build, never drop a
# target): FreeBSD riscv64 and powerpc64le (pkg.FreeBSD.org has only base
# and kmods there) and NetBSD 11 riscv64 (pkgsrc's binaries come with no
# checksum list, so the air-gap media cannot carry them).  The same nginx as
# build-nginx.sh builds natively: the same pins and configure arguments
# (configure-args.sh), OpenSSL 3.5, PCRE2 and zlib linked in statically.
#
#   sh installer/nginx-pq/build-nginx-cross.sh NAME ARCH OUT.tar.gz
#
#   NAME ARCH  a leg of installer/cross/targets (freebsd14 riscv64, ...)
#   OUT        the tree, rooted at / as build-nginx.sh writes it, for
#              installer/cross/package-cross.sh; OUT minus .tar.gz plus
#              -tests.tar.gz holds the answered configure tests and an
#              openssl client (installer/cross/smoke-packages.sh uses both)
#
# The toolchain is installer/cross's (clang, lld and the release's base
# system as sysroot; CROSS_CACHE, default ~/.cache/sysmanage-cross).  Every
# source must match both pinned digests.  Fails unless every ELF file is
# for the processor and links only base libraries other than the base
# OpenSSL (installer/cross/finish.sh), nothing exceeds rv64gc on riscv64,
# and the binary carries OpenSSL 3.5.  Running it (nginx -t, a TLS page with
# X25519MLKEM768) is installer/cross/smoke-packages.sh's job, in an emulated
# VM.

set -eu

[ $# -eq 3 ] || { sed -n '5,27p' "$0" >&2; exit 2; }
NAME=$1
ARCH=$2
OUT=$3
case "$OUT" in /*) ;; *) OUT=$(pwd)/$OUT ;; esac
HERE=$(cd "$(dirname "$0")" && pwd)
CROSS_DIR=$(cd "$HERE/../cross" && pwd)
# shellcheck source=installer/cross/lib.sh
. "$CROSS_DIR/lib.sh"
# shellcheck source=installer/cross/isa-gate.sh
. "$CROSS_DIR/isa-gate.sh"
# shellcheck source=installer/cross/finish.sh
. "$CROSS_DIR/finish.sh"
cross_init "$NAME" "$ARCH"
# shellcheck source=installer/nginx-pq/pins
. "$HERE/pins"
cross_toolchain >&2

case "$CROSS_OS" in
	freebsd) PLATFORM=FreeBSD ;;
	netbsd) PLATFORM=NetBSD ;;
esac
PREFIX=$BASE_PREFIX/lib/sysmanage-nginx
STATE=/var/db/sysmanage-nginx
LOGS=/var/log/sysmanage-nginx
NWORK=$LEGDIR/nginx
NDEPS=$NWORK/deps
STAGE_ROOT=$NWORK/stage
TESTS=$NWORK/tests
rm -rf "$NWORK"
mkdir -p "$NWORK/src" "$NDEPS" "$STAGE_ROOT" "$TESTS"
PATH="$TOOLS:$PATH"
export PATH

say "Sources"
for src in "$NGINX_URL $NGINX_SHA256 $NGINX_SHA512" "$PCRE2_URL $PCRE2_SHA256 $PCRE2_SHA512" \
	"$ZLIB_URL $ZLIB_SHA256 $ZLIB_SHA512" "$OPENSSL_URL $OPENSSL_SHA256 $OPENSSL_SHA512"; do
	# shellcheck disable=SC2086  # URL SHA256 SHA512
	set -- $src
	cross_fetch "$1" "$DL/$(basename "$1")" "$2" "$3"
	tar -xzf "$DL/$(basename "$1")" -C "$NWORK/src"
done

say "OpenSSL $OPENSSL_VERSION ($OPENSSL_TARGET)"
# Its configuration directory is inside the prefix, as the native build's
# (build-nginx.sh says why: never the OS's openssl.cnf).
cross_build_openssl "$NWORK/src/openssl-$OPENSSL_VERSION" "$NDEPS" "$PREFIX/ssl" "$NWORK/openssl"

say "PCRE2 $PCRE2_VERSION"
# The JIT as the native builds have it, except on NetBSD riscv64: there it
# calls __clear_cache, which the base system's static libgcc lacks (only
# libgcc_s.so has it; "undefined symbol: __clear_cache", 2026-12-22), and
# nginx matches regular expressions without it just the same.
JIT=--enable-jit
NGINX_JIT=--with-pcre-jit
if [ "$CROSS_OS:$CROSS_ARCH" = netbsd:riscv64 ]; then
	JIT=--disable-jit
	NGINX_JIT=""
fi
cd "$NWORK/src/pcre2-$PCRE2_VERSION"
cross_logged "$NWORK/pcre2-configure.log" env CC="$CROSS_CC" AR="$LLVM_BIN/llvm-ar" \
	RANLIB="$LLVM_BIN/llvm-ranlib" CFLAGS="-O2 -fPIC" \
	./configure --build="$BUILD_TRIPLE" --host="$TRIPLE" --prefix="$NDEPS" \
	--disable-shared --enable-static --with-pic "$JIT" \
	--disable-pcre2grep-jit --disable-pcre2grep-callout-fork
cross_logged "$NWORK/pcre2-build.log" make -j"$JOBS"
cross_logged "$NWORK/pcre2-install.log" make install

say "zlib $ZLIB_VERSION"
cd "$NWORK/src/zlib-$ZLIB_VERSION"
cross_logged "$NWORK/zlib-configure.log" env CC="$CROSS_CC" AR="$LLVM_BIN/llvm-ar" \
	RANLIB="$LLVM_BIN/llvm-ranlib" CFLAGS="-O2 -fPIC" CHOST="$TRIPLE" \
	./configure --static --prefix="$NDEPS"
cross_logged "$NWORK/zlib-build.log" make -j"$JOBS"
cross_logged "$NWORK/zlib-install.log" make install
for lib in libssl.a libcrypto.a libpcre2-8.a libz.a; do
	[ -s "$NDEPS/lib/$lib" ] || die "$lib was not built"
done
# Only the static libraries: -lz and -lssl must not find a shared one of
# the sysroot's first (the base OpenSSL is 3.0).
rm -f "$NDEPS"/lib/*.so* "$NDEPS"/lib/*.la

say "nginx $NGINX_VERSION for $PLATFORM $CROSS_RELEASE $CROSS_ARCH"
SRC=$NWORK/src/nginx-$NGINX_VERSION
python3 -I "$HERE/cross_configure.py" "$SRC"
cd "$SRC"
# shellcheck source=installer/nginx-pq/configure-args.sh
. "$HERE/configure-args.sh"
# Hardened as build-nginx.sh's; -Wl,--exclude-libs keeps the static
# libraries' symbols out of the binary's dynamic table (lib.sh).
CC_OPT="-O2 -fstack-protector-strong -fPIE -I$NDEPS/include"
LD_OPT="-pie -Wl,-z,relro -Wl,-z,now -L$NDEPS/lib -Wl,--exclude-libs,ALL"
# shellcheck disable=SC2086  # NGINX_ARGS is a word list without spaces
cross_logged "$NWORK/nginx-configure.log" env NGX_CROSS_OS="$CROSS_OS" \
	NGX_CROSS_ANSWERS="$HERE/cross-answers" NGX_CROSS_TESTS="$TESTS" \
	NGX_CROSS_SYSROOT="$SYSROOT" \
	./configure $NGINX_ARGS --crossbuild="$PLATFORM:$CROSS_RELEASE:$CROSS_ARCH" \
	--with-cc="$CROSS_CC" --with-cpp="$CROSS_CC -E" $NGINX_JIT \
	--with-cc-opt="$CC_OPT" --with-ld-opt="$LD_OPT"
grep -q "using system PCRE2 library" "$NWORK/nginx-configure.log" ||
	die "configure did not find PCRE2 (log: $NWORK/nginx-configure.log)"
grep -q "using system OpenSSL library" "$NWORK/nginx-configure.log" ||
	die "configure did not find OpenSSL (log: $NWORK/nginx-configure.log)"
[ -s "$TESTS/INDEX" ] || die "configure answered no run test (cross_configure.py did not apply?)"
cross_logged "$NWORK/nginx-build.log" make -j"$JOBS"
cross_logged "$NWORK/nginx-install.log" make install DESTDIR="$STAGE_ROOT"
# Ours, not the build's: the package supplies the configuration.
rm -f "$STAGE_ROOT$PREFIX"/conf/*.default "$STAGE_ROOT$PREFIX/conf/nginx.conf"
rm -rf "$STAGE_ROOT$PREFIX/html" "$STAGE_ROOT$PREFIX/logs" "${STAGE_ROOT:?}/var"

say "Checks"
NGINX=$STAGE_ROOT$PREFIX/sbin/nginx
cross_finish "$STAGE_ROOT"
# nginx -V cannot run here; the version string OpenSSL compiles in can be
# read (smoke-packages.sh runs nginx -V on the target).
strings "$NGINX" | grep -q "^OpenSSL $OPENSSL_VERSION " ||
	die "$NGINX does not carry OpenSSL $OPENSSL_VERSION"
"$LLVM_BIN/llvm-readelf" -d "$NGINX" | grep -q 'FLAGS.*\(NOW\|BIND_NOW\)' ||
	die "$NGINX is not linked with -z now"

# The configure tests and the openssl command OpenSSL's build made (static
# OpenSSL 3.5) go to the smoke test: it runs the tests on the target, and
# uses openssl as its post-quantum client.
cp "$NWORK/src/openssl-$OPENSSL_VERSION/apps/openssl" "$TESTS/openssl"
cross_finish "$TESTS"

say "Archive"
cat > "$STAGE_ROOT$PREFIX/SYSMANAGE-NGINX" <<EOF
nginx $NGINX_VERSION $NGINX_SHA256
openssl $OPENSSL_VERSION $OPENSSL_SHA256
pcre2 $PCRE2_VERSION $PCRE2_SHA256
zlib $ZLIB_VERSION $ZLIB_SHA256
os $PLATFORM $CROSS_RELEASE $CROSS_ARCH (cross-built on $(uname -sm), $TRIPLE)
logs $LOGS
state $STATE
EOF
mkdir -p "$(dirname "$OUT")"
if tar --version 2>/dev/null | grep -q 'GNU tar'; then
	OWNER="--owner=0 --group=0 --numeric-owner"
else
	OWNER="--uid 0 --gid 0 --numeric-owner"
fi
# shellcheck disable=SC2086  # OWNER is a word list
(cd "$STAGE_ROOT" && tar $OWNER -czf "$OUT" "${PREFIX#/}")
TESTS_OUT=${OUT%.tar.gz}-tests.tar.gz
# shellcheck disable=SC2086  # OWNER is a word list
(cd "$NWORK" && tar $OWNER -czf "$TESTS_OUT" tests)
ls -l "$OUT" "$TESTS_OUT"
sed 's/^/  /' "$TESTS/INDEX"
