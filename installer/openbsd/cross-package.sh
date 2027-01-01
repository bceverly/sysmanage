#!/bin/sh
# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# Cross-build the OpenBSD server package for a processor other than amd64 on
# Linux (ROADMAP 28.37; job build-openbsd-packages-cross), in place of
# installer/bsd-lab/openbsd-package.sh in an emulated OpenBSD.  The same
# port and the same "libs" distfile (job build-openbsd-libs): its
# post-extract, its do-build's two compiles with OpenBSD's clang against the
# release's sets and packages (psycopg-c against the release's libpq, and
# _pqnative.so, both for the release's own python), its do-install run by
# bmake, its PLIST template completed as `make update-plist` does, DESCR
# and MESSAGE; REVISION 0, so the package declares sysmanage-VERSIONp0 as
# the native build does.  Run from the repository root:
#
#   sh installer/openbsd/cross-package.sh VERSION NAME MACHINE LIBS_DIR OUT_DIR
#
#   NAME MACHINE  a leg of installer/cross/openbsd-targets (openbsd80 arm64)
#   LIBS_DIR      holds sysmanage-VERSION-openbsd.tar.gz and, from CI, its
#                 distinfo (checked when present)
#   OUT_DIR       receives sysmanage-VERSION-openbsdNN-MACHINE.tgz, the
#                 native jobs' file name
#
# Needs OpenBSD's own clang and lld built for Linux (sh installer/cross/
# openbsd-llvm.sh NAME, or OBSD_LLVM naming one), the build machine's llvm
# tools, bmake and curl.  The package is unsigned (as the native one is
# until scripts/sign-release-packages.sh); installer/cross/smoke-openbsd.sh
# installs and runs it on its release and processor.

set -eu

[ $# -eq 5 ] || { sed -n '17,25p' "$0" >&2; exit 2; }
VERSION=${1#v}
CROSS_DIR=$(cd "$(dirname "$0")/../cross" && pwd)
# shellcheck source=installer/cross/openbsd.sh
. "$CROSS_DIR/openbsd.sh"
obsd_init "$2" "$3"
LIBS=$(cd "$4" && pwd)
OUT=$(mkdir -p "$5" && cd "$5" && pwd)
PORT=$REPO/installer/openbsd
DISTFILE=sysmanage-$VERSION-openbsd.tar.gz
[ -f "$LIBS/$DISTFILE" ] || die "no $LIBS/$DISTFILE"
obsd_toolchain python postgresql-client

# make checksum: distinfo holds the distfile's SHA-256 in base64.
if [ -f "$LIBS/distinfo" ]; then
	want=$(sed -n "s/^SHA256 ($DISTFILE) = //p" "$LIBS/distinfo")
	got=$(python3 -I -c 'import base64, hashlib, sys; print(base64.b64encode(hashlib.sha256(open(sys.argv[1], "rb").read()).digest()).decode())' "$LIBS/$DISTFILE")
	[ -n "$want" ] && [ "$want" = "$got" ] || die "$DISTFILE does not match distinfo"
	echo "$DISTFILE: distinfo SHA-256 OK" >&2
fi

say "extract, post-extract"
WRKDIR=$WORK/port
WRKSRC=$WRKDIR/sysmanage-$VERSION-openbsd
rm -rf "$WRKDIR"
mkdir -p "$WRKDIR"
tar -xzf "$LIBS/$DISTFILE" -C "$WRKDIR"
[ -d "$WRKSRC" ] || die "$DISTFILE has no sysmanage-$VERSION-openbsd/"
obsd_bmake "$PORT" post-extract V="$VERSION" WRKSRC="$WRKSRC" >/dev/null

say "do-build: psycopg-c for python $(obsd_pyvar VERSION), against libpq"
[ -f "$WRKSRC/psycopg-c/pyproject.toml" ] || die "the distfile has no psycopg-c source"
PYINC=$SYSROOT/usr/local/include/python$(obsd_pyvar VERSION)
PGINC=$SYSROOT/usr/local/include/postgresql
EXT=$(obsd_pyvar EXT_SUFFIX)
# The target Python's CFLAGS and LDSHARED, as setuptools would take them.
CFLAGS=$(obsd_pyvar CFLAGS)
LDSHARED=$(obsd_pyvar LDSHARED | sed 's/^cc //; s#-L/usr/local/lib/*##')
BUILD=$WRKDIR/psycopg-c-build
mkdir -p "$BUILD"
# The two extensions of psycopg-c's pyproject.toml (ext-modules); its
# build_ext adds libpq (pg_config's includedir and libdir).
(
	cd "$WRKSRC/psycopg-c"
	# shellcheck disable=SC2086  # flag lists
	for src in psycopg_c/_psycopg.c psycopg_c/types/numutils.c psycopg_c/pq.c; do
		obj=$BUILD/$(echo "$src" | tr / _).o
		"$CROSS_CC" $CFLAGS -I"$PGINC" -I"$PYINC" -c "$src" -o "$obj" 2> "$obj.log" ||
			{ tail -30 "$obj.log" >&2; die "psycopg-c: $src did not compile"; }
	done
	# shellcheck disable=SC2086
	"$CROSS_CC" $LDSHARED "$BUILD/psycopg_c__psycopg.c.o" "$BUILD/psycopg_c_types_numutils.c.o" \
		-lpq -o "$BUILD/_psycopg$EXT"
	# shellcheck disable=SC2086
	"$CROSS_CC" $LDSHARED "$BUILD/psycopg_c_pq.c.o" -lpq -o "$BUILD/pq$EXT"
) || exit 1
# The wheel the port's do-install unzips into pip-packages: the package's
# Python files and package data (pyproject.toml: *.pyi, *.pxd, py.typed;
# never the .c sources), the two extensions, and its dist-info.
mkdir -p "$WRKDIR/psycopg-c-dist"
python3 -I - "$WRKSRC/psycopg-c" "$BUILD" "$EXT" "$WRKDIR/psycopg-c-dist" <<-'PY' || die "the psycopg-c wheel was not written"
import base64, hashlib, pathlib, re, sys, zipfile
src, build, dist = (pathlib.Path(arg) for arg in (sys.argv[1], sys.argv[2], sys.argv[4]))
ext = sys.argv[3]
meta = (src / "PKG-INFO").read_text(encoding="utf-8")
version = re.search(r"^Version: (\S+)", meta, re.M).group(1)
info = f"psycopg_c-{version}.dist-info"
files = {}
for path in sorted((src / "psycopg_c").rglob("*")):
    if path.is_file() and (path.suffix in (".py", ".pyi", ".pxd") or path.name == "py.typed"):
        files["psycopg_c/" + path.relative_to(src / "psycopg_c").as_posix()] = path.read_bytes()
for name in ("_psycopg", "pq"):
    files[f"psycopg_c/{name}{ext}"] = (build / f"{name}{ext}").read_bytes()
files[f"{info}/METADATA"] = meta.encode("utf-8")
files[f"{info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: sysmanage installer/openbsd/cross-package.sh\nRoot-Is-Purelib: false\nTag: cp3-none-openbsd\n"
files[f"{info}/top_level.txt"] = b"psycopg_c\n"
files[f"{info}/licenses/LICENSE.txt"] = (src / "LICENSE.txt").read_bytes()
record = "".join(
    f"{name},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}\n"
    for name, data in files.items()
) + f"{info}/RECORD,,\n"
files[f"{info}/RECORD"] = record.encode("utf-8")
out = dist / f"psycopg_c-{version}-cp3-none-openbsd.whl"
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as whl:
    for name, data in files.items():
        entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        entry.external_attr = 0o644 << 16
        whl.writestr(entry, data, zipfile.ZIP_DEFLATED)
print(out)
PY

say "do-build: _pqnative.so"
rm -f "$WRKSRC/backend/security/pqnative/_pqnative.so"
obsd_build_pqnative "$WRKSRC/backend/security/pqnative"

say "do-install"
FAKE=$WRKDIR/fake
obsd_fake "$PORT" "$WRKSRC" "$WRKDIR" "$FAKE"
obsd_check_elf "$FAKE"
# installer/bsd-lab/openbsd-package.sh's checks of the native package.
L=$FAKE/usr/local
for want in share/sysmanage/frontend/index.html libexec/sysmanage/pip-packages/fastapi \
	libexec/sysmanage/pip-packages/psycopg_c/pq"$EXT" libexec/sysmanage/backend/main.py \
	bin/sysmanage-migrate; do
	[ -e "$L/$want" ] || die "the fake tree has no $want"
done

NODOT=$(echo "$OBSD_RELEASE" | tr -d '.')
PKG=$OUT/sysmanage-$VERSION-openbsd$NODOT-$OBSD_MACHINE.tgz
say "Package $(basename "$PKG")"
obsd_pack "$PORT" "$FAKE" "$PKG" "sysmanage-${VERSION}p0" www/sysmanage \
	"$PORT/cross-depends" --generate
ls -l "$PKG"
