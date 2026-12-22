#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Make an nginx source tree's configure work for a cross build.

nginx's configure compiles small test programs and RUNS some of them: the
size of int, long, off_t and the rest, the byte order, and a dozen
features (kqueue's EVFILT_TIMER, shared mmap, System V shared memory, POSIX
semaphores, gcc atomics...).  A FreeBSD or NetBSD riscv64 / powerpc64le
program cannot run on the Linux build machine, so installer/nginx-pq/
build-nginx-cross.sh calls this first.  It edits the unpacked tree the way
Buildroot's and OpenWrt's nginx patches do, with one difference: nothing is
guessed.

* sizes and byte order are decided by the compiler (a test that compiles
  only when ``sizeof(T) == N``, and ``__BYTE_ORDER__``), not by running;
* every run test is answered from cross-answers (by operating system and
  test name, as configure prints it); a test with no answer stops
  configure, so a new upstream test is never answered by default;
* each answered test's program is kept in NGX_CROSS_TESTS with the answer
  given for it, so the emulated smoke test (installer/cross/smoke-packages.sh)
  runs them on
  the real system and fails if any answer was wrong;
* ``--crossbuild=OS:RELEASE:MACHINE`` sets the machine from its third part
  (upstream sets "i386", which turns on unaligned access), and FreeBSD's
  __FreeBSD_version is read from the sysroot instead of this machine.

Every edit checks that the text it replaces is there exactly as expected,
so an nginx release that changes these files fails here, loudly, instead of
building with a guess.

Usage: cross_configure.py NGINX_SOURCE_DIR
"""

import sys
from pathlib import Path

# auto/cross: the functions the edited scripts call.  NGX_CROSS_OS,
# NGX_CROSS_ANSWERS, NGX_CROSS_TESTS and NGX_CROSS_SYSROOT come from the
# environment (build-nginx-cross.sh).
AUTO_CROSS = r"""
# Added by installer/nginx-pq/cross_configure.py: answers for run tests.

ngx_cross_answer() {
    awk -F'\t' -v os="$NGX_CROSS_OS" -v f="$1" \
        '$1 !~ /^#/ && ($1 == os || $1 == "*") && $2 == f {print $3; exit}' \
        "$NGX_CROSS_ANSWERS"
}

# ngx_cross_keep PROGRAM EXPECTED: keep the test program for the smoke test.
ngx_cross_keep() {
    ngx_cross_n=`ls "$NGX_CROSS_TESTS" | grep -c '^t[0-9]'`
    ngx_cross_n=`expr $ngx_cross_n + 1`
    cp "$1" "$NGX_CROSS_TESTS/t$ngx_cross_n"
    printf 't%s\t%s\t%s\n' "$ngx_cross_n" "$2" "$ngx_feature" \
        >> "$NGX_CROSS_TESTS/INDEX"
}

# ngx_cross_run PROGRAM: the status the program would exit with.
ngx_cross_run() {
    ngx_cross_a=`ngx_cross_answer "$ngx_feature"`
    case "$ngx_cross_a" in
        yes) ngx_cross_keep "$1" 0; return 0 ;;
        no) ngx_cross_keep "$1" 1; return 1 ;;
        unused) return 1 ;;
        [0-9]*) [ "$ngx_feature_run" = value ] && return 0 ;;
    esac
    echo "cross_configure: no answer for \"$ngx_feature\" on $NGX_CROSS_OS" \
         "in $NGX_CROSS_ANSWERS" >&2
    exit 1
}

# ngx_cross_compiles DECLARATION: whether a file holding it compiles.
ngx_cross_compiles() {
    cat << END > $NGX_AUTOTEST.c
#include <sys/types.h>
#include <sys/time.h>
$NGX_INCLUDE_UNISTD_H
#include <signal.h>
#include <stdio.h>
#include <sys/resource.h>
$NGX_INCLUDE_INTTYPES_H
$NGX_INCLUDE_AUTO_CONFIG_H
$1
int main(void) { return 0; }
END
    $CC $CC_TEST_FLAGS $CC_AUX_FLAGS -c -o $NGX_AUTOTEST.o $NGX_AUTOTEST.c \
        >> $NGX_AUTOCONF_ERR 2>&1
}
"""

# (file, old text, new text): each old text must occur exactly as often as
# the count says.
EDITS = (
    (
        "configure",
        ". auto/options\n",
        ". auto/options\n. auto/cross\n",
        1,
    ),
    (
        "configure",
        "    NGX_SYSTEM=$NGX_PLATFORM\n    NGX_MACHINE=i386\n",
        "    NGX_SYSTEM=`echo $NGX_PLATFORM | cut -d: -f1`\n"
        "    NGX_RELEASE=`echo $NGX_PLATFORM | cut -d: -f2`\n"
        "    NGX_MACHINE=`echo $NGX_PLATFORM | cut -d: -f3`\n",
        1,
    ),
    (
        "auto/feature",
        "if /bin/sh -c $NGX_AUTOTEST >> $NGX_AUTOCONF_ERR 2>&1; then",
        "if ngx_cross_run $NGX_AUTOTEST >> $NGX_AUTOCONF_ERR 2>&1; then",
        3,
    ),
    (
        "auto/feature",
        "#define $ngx_feature_name  `$NGX_AUTOTEST`",
        '#define $ngx_feature_name  `ngx_cross_answer "$ngx_feature"`',
        1,
    ),
    (
        "auto/types/sizeof",
        "if [ -x $NGX_AUTOTEST ]; then\n"
        "    ngx_size=`$NGX_AUTOTEST`\n"
        '    echo " $ngx_size bytes"\nfi\n',
        "for ngx_cross_size in 1 2 4 8 16; do\n"
        '    if ngx_cross_compiles "char ngx_cross_t[(sizeof($ngx_type) == '
        '$ngx_cross_size) ? 1 : -1];"; then\n'
        "        ngx_size=$ngx_cross_size\n"
        '        echo " $ngx_size bytes"\n'
        "        break\n"
        "    fi\n"
        "done\n",
        1,
    ),
    (
        "auto/endianness",
        "    if $NGX_AUTOTEST >/dev/null 2>&1; then",
        '    if ngx_cross_compiles "#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__\n'
        '#error big endian\n#endif"; then',
        1,
    ),
    (
        "auto/os/freebsd",
        '`grep "#define __FreeBSD_version" /usr/include/osreldate.h',
        '`grep "#define __FreeBSD_version" $NGX_CROSS_SYSROOT/usr/include/osreldate.h',
        1,
    ),
    (
        "auto/os/freebsd",
        "osreldate=`/sbin/sysctl -n kern.osreldate`",
        "osreldate=$version",
        1,
    ),
)


class CrossConfigureError(Exception):
    """An edit's text is not in the tree as expected."""


def apply(tree: Path) -> list:
    """Edit the nginx tree at ``tree``; returns the files changed."""
    changed = []
    texts = {}
    for name, old, new, count in EDITS:
        path = tree / name
        if name not in texts:
            if not path.is_file():
                raise CrossConfigureError(f"{path} is missing")
            texts[name] = path.read_text(encoding="utf-8")
        found = texts[name].count(old)
        if found != count:
            raise CrossConfigureError(
                f"{name}: expected {count} of {old.splitlines()[0]!r}, found {found}"
                " (a new nginx release? check the edit by hand)"
            )
        texts[name] = texts[name].replace(old, new)
    for name, text in texts.items():
        (tree / name).write_text(text, encoding="utf-8")
        changed.append(name)
    (tree / "auto" / "cross").write_text(AUTO_CROSS.lstrip("\n"), encoding="utf-8")
    changed.append("auto/cross")
    return changed


def main(argv: list) -> int:
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        changed = apply(Path(argv[1]))
    except CrossConfigureError as exc:
        print(f"cross_configure.py: {exc}", file=sys.stderr)
        return 1
    print(f"cross_configure.py: edited {', '.join(changed)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
