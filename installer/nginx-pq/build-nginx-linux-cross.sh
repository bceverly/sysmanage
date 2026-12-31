#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Cross-build sysmanage-nginx for the Linux processors the release used to
# build under QEMU (ROADMAP 28.37): riscv64, ppc64le and s390x, glibc and
# Alpine's musl.  The same nginx as build-nginx.sh builds natively: the same
# pins and configure arguments (configure-args.sh), OpenSSL 3.5, PCRE2 and
# zlib linked in statically, hardened the same way.
#
#   sh installer/nginx-pq/build-nginx-linux-cross.sh NAME SYSROOT.tar.gz OUT.tar.gz
#
#   NAME     linux-riscv64, linux-ppc64le, linux-s390x, alpine-riscv64,
#            alpine-ppc64le or alpine-s390x (the release's leg names)
#   SYSROOT  installer/cross/linux-sysroot.sh's archive, made in a native
#            container of the release the binary is for (Ubuntu 22.04 for
#            linux-riscv64, AlmaLinux 8 for the other glibc legs, Alpine 3.22)
#   OUT      the tree, rooted at / as build-nginx.sh writes it (for
#            package-linux.sh / package-alpine.sh); OUT minus .tar.gz plus
#            -tests.tar.gz holds the answered configure tests and an openssl
#            client, which installer/cross/smoke-packages.sh runs on the
#            target, emulated
#
# The compiler is this machine's clang and lld (installer/cross/
# linux-toolchain.sh); nothing runs under emulation.  Every source must
# match both pinned digests.  Fails unless the binary is for the processor,
# links nothing but the C library, carries OpenSSL 3.5 and is linked with
# -z now, and nothing exceeds rv64gc on riscv64.  Work files go under
# CROSS_CACHE (default ~/.cache/sysmanage-cross).

set -eu

[ $# -eq 3 ] || { sed -n '5,30p' "$0" >&2; exit 2; }
NAME=$1
SYSROOT_TAR=$(cd "$(dirname "$2")" && pwd)/$(basename "$2")
OUT=$3
case "$OUT" in /*) ;; *) OUT=$(pwd)/$OUT ;; esac
HERE=$(cd "$(dirname "$0")" && pwd)
CROSS_DIR=$(cd "$HERE/../cross" && pwd)
say() { printf '\n==> %s\n' "$*" >&2; }
die() { echo "build-nginx-linux-cross.sh: $*" >&2; exit 1; }
case "$NAME" in
	linux-riscv64 | linux-ppc64le | linux-s390x) LIBC=gnu ;;
	alpine-riscv64 | alpine-ppc64le | alpine-s390x) LIBC=musl ;;
	*) die "no such leg: $NAME" ;;
esac
ARCH=${NAME#*-}
# shellcheck source=installer/cross/linux-toolchain.sh
. "$CROSS_DIR/linux-toolchain.sh"
# shellcheck source=installer/bsd-python/digests.sh
. "$CROSS_DIR/../bsd-python/digests.sh"
# shellcheck source=installer/nginx-pq/pins
. "$HERE/pins"
# shellcheck source=installer/bsd-python/pins
. "$HERE/../bsd-python/pins"

CROSS_CACHE=${CROSS_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/sysmanage-cross}
DL=$CROSS_CACHE/dl
NWORK=$CROSS_CACHE/nginx-$NAME
rm -rf "$NWORK"
mkdir -p "$DL" "$NWORK/src"
linux_cross_init "$LIBC" "$ARCH" "$SYSROOT_TAR" "$NWORK"
PREFIX=/usr/lib/sysmanage-nginx
STATE=/var/lib/sysmanage-nginx
LOGS=/var/log/sysmanage-nginx
NDEPS=$NWORK/deps
STAGE_ROOT=$NWORK/stage
TESTS=$NWORK/tests
mkdir -p "$NDEPS" "$STAGE_ROOT" "$TESTS"
logged() {
	log=$1
	shift
	"$@" > "$log" 2>&1 || { tail -40 "$log" >&2; die "failed: $* (log: $log)"; }
}

say "Sources"
for src in "$NGINX_URL $NGINX_SHA256 $NGINX_SHA512" "$PCRE2_URL $PCRE2_SHA256 $PCRE2_SHA512" \
	"$ZLIB_URL $ZLIB_SHA256 $ZLIB_SHA512" "$OPENSSL_URL $OPENSSL_SHA256 $OPENSSL_SHA512"; do
	# shellcheck disable=SC2086  # URL SHA256 SHA512
	set -- $src
	file=$DL/$(basename "$1")
	if ! digests_match "$file" "$2" "$3"; then
		curl -fsSL --retry 5 --retry-delay 10 --retry-all-errors --proto '=https' -o "$file.part" "$1" ||
			die "cannot download $1"
		digests_verify "$(basename "$1")" "$file.part" "$2" "$3" || { rm -f "$file.part"; die "$1 is not the pinned file"; }
		mv "$file.part" "$file"
	fi
	tar -xzf "$file" -C "$NWORK/src"
done

say "OpenSSL $OPENSSL_VERSION ($OPENSSL_TARGET)"
# As build-nginx.sh: static, its configuration directory inside the prefix
# (never the OS's openssl.cnf, whose crypto policy may offer no ML-KEM).
# riscv64 is no-asm, as installer/cross/lib.sh's cross_build_openssl: its
# assembly carries vector and bit-manipulation paths (.word-encoded, so
# -march cannot stop them) that the ISA gate below refuses -- 550 vle32.v
# and 310 vaesem.vs in nginx (2026-12-31).  Linux would pick them only
# where the kernel reports the extension, but the gate admits nothing past
# rv64gc, so a binary is checked by what it holds, not by what it might run.
ASM=""
[ "$MACHINE" = riscv64 ] && ASM=no-asm
cd "$NWORK/src/openssl-$OPENSSL_VERSION"
# shellcheck disable=SC2086  # ASM is empty or one word
logged "$NWORK/openssl-configure.log" env CC="$CROSS_CC" AR="$LLVM_BIN/llvm-ar" \
	RANLIB="$LLVM_BIN/llvm-ranlib" ./Configure "$OPENSSL_TARGET" $ASM \
	no-shared no-module no-tests no-docs -fPIC \
	--prefix="$NDEPS" --libdir=lib --openssldir="$PREFIX/ssl"
logged "$NWORK/openssl-build.log" make -j"$JOBS"
logged "$NWORK/openssl-install.log" make install_sw

say "PCRE2 $PCRE2_VERSION"
cd "$NWORK/src/pcre2-$PCRE2_VERSION"
logged "$NWORK/pcre2-configure.log" env CC="$CROSS_CC" AR="$LLVM_BIN/llvm-ar" \
	RANLIB="$LLVM_BIN/llvm-ranlib" CFLAGS="-O2 -fPIC" \
	./configure --build="$BUILD_TRIPLE" --host="$TRIPLE" --prefix="$NDEPS" \
	--disable-shared --enable-static --with-pic --enable-jit \
	--disable-pcre2grep-jit --disable-pcre2grep-callout-fork
logged "$NWORK/pcre2-build.log" make -j"$JOBS"
logged "$NWORK/pcre2-install.log" make install

say "zlib $ZLIB_VERSION"
cd "$NWORK/src/zlib-$ZLIB_VERSION"
logged "$NWORK/zlib-configure.log" env CC="$CROSS_CC" AR="$LLVM_BIN/llvm-ar" \
	RANLIB="$LLVM_BIN/llvm-ranlib" CFLAGS="-O2 -fPIC" CHOST="$TRIPLE" \
	./configure --static --prefix="$NDEPS"
logged "$NWORK/zlib-build.log" make -j"$JOBS"
logged "$NWORK/zlib-install.log" make install
for lib in libssl.a libcrypto.a libpcre2-8.a libz.a; do
	[ -s "$NDEPS/lib/$lib" ] || die "$lib was not built"
done
rm -f "$NDEPS"/lib/*.so* "$NDEPS"/lib/*.la

say "nginx $NGINX_VERSION for Linux $MACHINE ($SYSROOT_RELEASE, $LIBC)"
SRC=$NWORK/src/nginx-$NGINX_VERSION
python3 -I "$HERE/cross_configure.py" "$SRC"
cd "$SRC"
# shellcheck source=installer/nginx-pq/configure-args.sh
. "$HERE/configure-args.sh"
# Hardened as build-nginx.sh's Linux build; -Wl,--exclude-libs keeps the
# static libraries' symbols out of the binary's dynamic table.
CC_OPT="-O2 -fstack-protector-strong -D_FORTIFY_SOURCE=2 -fPIE -I$NDEPS/include"
LD_OPT="-pie -Wl,-z,relro -Wl,-z,now -L$NDEPS/lib -Wl,--exclude-libs,ALL"
# musl's CMSG_NXTHDR compares a size_t with a ptrdiff_t, which clang reports
# in nginx's code where the macro expands, and nginx builds with -Werror
# (ngx_event_udp.c, Alpine 3.22 s390x, 2026-12-31).  GCC, Alpine's own
# compiler, does not warn there.
[ "$LIBC" = musl ] && CC_OPT="$CC_OPT -Wno-sign-compare"
# shellcheck disable=SC2086  # NGINX_ARGS is a word list without spaces
logged "$NWORK/nginx-configure.log" env NGX_CROSS_OS="linux-$LIBC" \
	NGX_CROSS_ANSWERS="$HERE/cross-answers" NGX_CROSS_TESTS="$TESTS" \
	NGX_CROSS_SYSROOT="$SYSROOT" \
	./configure $NGINX_ARGS --crossbuild="Linux:cross:$MACHINE" \
	--with-cc="$CROSS_CC" --with-cpp="$CROSS_CC -E" --with-pcre-jit \
	--with-cc-opt="$CC_OPT" --with-ld-opt="$LD_OPT"
grep -q "using system PCRE2 library" "$NWORK/nginx-configure.log" ||
	die "configure did not find PCRE2 (log: $NWORK/nginx-configure.log)"
grep -q "using system OpenSSL library" "$NWORK/nginx-configure.log" ||
	die "configure did not find OpenSSL (log: $NWORK/nginx-configure.log)"
grep -q "using system zlib library" "$NWORK/nginx-configure.log" ||
	die "configure did not find zlib (log: $NWORK/nginx-configure.log)"
grep -q "+ using threads" "$NWORK/nginx-configure.log" ||
	die "configure did not enable threads (log: $NWORK/nginx-configure.log)"
[ -s "$TESTS/INDEX" ] || die "configure answered no run test (cross_configure.py did not apply?)"
logged "$NWORK/nginx-build.log" make -j"$JOBS"
logged "$NWORK/nginx-install.log" make install DESTDIR="$STAGE_ROOT"
rm -f "$STAGE_ROOT$PREFIX"/conf/*.default "$STAGE_ROOT$PREFIX/conf/nginx.conf"
rm -rf "$STAGE_ROOT$PREFIX/html" "$STAGE_ROOT$PREFIX/logs" "${STAGE_ROOT:?}/var"

say "Checks"
NGINX=$STAGE_ROOT$PREFIX/sbin/nginx
OPENSSL_CLI=$NWORK/src/openssl-$OPENSSL_VERSION/apps/openssl
"$LLVM_BIN/llvm-strip" --strip-unneeded "$NGINX" "$OPENSSL_CLI"
# Only the C library, as build-nginx.sh's ALLOWED.
ALLOWED="libc.so.6 libpthread.so.0 libdl.so.2 libm.so.6 librt.so.1 ld-linux-riscv64-lp64d.so.1 ld64.so.2 ld64.so.1 ld-linux-x86-64.so.2 ld-linux-aarch64.so.1 libc.musl-*.so.1"
linux_cross_check_elf "$NGINX" "$ALLOWED" || die "$NGINX fails the checks above"
linux_cross_check_elf "$OPENSSL_CLI" "$ALLOWED" || die "$OPENSSL_CLI fails the checks above"
strings "$NGINX" | grep -q "^OpenSSL $OPENSSL_VERSION " || die "$NGINX does not carry OpenSSL $OPENSSL_VERSION"
"$LLVM_BIN/llvm-readelf" -d "$NGINX" | grep -q 'FLAGS.*\(NOW\|BIND_NOW\)' || die "$NGINX is not linked with -z now"
"$LLVM_BIN/llvm-readelf" -h "$NGINX" | grep -q 'Type: *DYN' || die "$NGINX is not a position-independent executable"
# The newest glibc symbol version it needs: never above the sysroot's.
if [ "$LIBC" = gnu ]; then
	newest=$("$LLVM_BIN/llvm-readelf" --dyn-syms "$NGINX" | grep -o 'GLIBC_[0-9.]*' | sort -t. -k1,1 -k2,2n -k3,3n -u | tail -1)
	echo "  newest glibc symbol version: $newest (sysroot: $SYSROOT_RELEASE)" >&2
fi
if [ "$MACHINE" = riscv64 ]; then
	# isa-gate.sh's binary gate: nothing past rv64gc (it reads these names).
	CROSS_ARCH=riscv64
	LEGDIR=$NWORK
	# shellcheck source=installer/cross/isa-gate.sh
	. "$CROSS_DIR/isa-gate.sh"
	isa_binary_gate "$STAGE_ROOT"
fi
cp "$OPENSSL_CLI" "$TESTS/openssl"

say "Archive"
cat > "$STAGE_ROOT$PREFIX/SYSMANAGE-NGINX" <<EOF
nginx $NGINX_VERSION $NGINX_SHA256
openssl $OPENSSL_VERSION $OPENSSL_SHA256
pcre2 $PCRE2_VERSION $PCRE2_SHA256
zlib $ZLIB_VERSION $ZLIB_SHA256
os Linux cross-built $MACHINE
cross $TRIPLE on $SYSROOT_RELEASE (built on $(uname -sm), clang $("$LLVM_BIN/clang" -dumpversion))
logs $LOGS
state $STATE
EOF
mkdir -p "$(dirname "$OUT")"
OWNER="--owner=0 --group=0 --numeric-owner"
# shellcheck disable=SC2086  # OWNER is a word list
(cd "$STAGE_ROOT" && tar $OWNER -czf "$OUT" "${PREFIX#/}")
TESTS_OUT=${OUT%.tar.gz}-tests.tar.gz
# shellcheck disable=SC2086  # OWNER is a word list
(cd "$NWORK" && tar $OWNER -czf "$TESTS_OUT" tests)
ls -l "$OUT" "$TESTS_OUT"
sed 's/^/  /' "$TESTS/INDEX"
