#!/bin/sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

#
# build-libs.sh -- assemble the "complete" OpenBSD distfile for the sysmanage
# port so the port itself can build FULLY OFFLINE (no pip / npm / compiler at
# port-build time; see installer/openbsd/Makefile).
#
# The distfile (sysmanage-<version>-openbsd.tar.gz, top dir
# sysmanage-<version>-openbsd/) bundles:
#   * the backend source,
#   * the pre-built web UI (frontend/dist -- must already exist under <srcdir>;
#     it is built on Linux in CI because that is faster than the emulated VM),
#   * the pure-Python dependency bundle (pip-packages/).
#
# The pip bundle is kept 100% pure-Python (no compiled .so) by taking the heavy
# C/Rust deps from OpenBSD ports (they are RUN_DEPENDS of the port and are
# pkg_add'd here only so the --system-site-packages venv treats them as already
# satisfied -- otherwise pip would rebuild cryptography/pydantic-core/... from
# source).  That keeps the distfile one-size-fits-all across OpenBSD/python
# versions.
#
# Run on OpenBSD, as root (it pkg_add's).  Usage:
#   build-libs.sh <version> <srcdir> <outdir>
#
set -e

VERSION="$1"
SRC="$2"
OUT="$3"

if [ -z "$VERSION" ] || [ -z "$SRC" ] || [ -z "$OUT" ]; then
	echo "usage: build-libs.sh <version> <srcdir> <outdir>" >&2
	exit 1
fi
if [ ! -d "$SRC/frontend/dist" ]; then
	echo "ERROR: $SRC/frontend/dist is missing -- build the frontend first." >&2
	exit 1
fi

TOP="sysmanage-${VERSION}-openbsd"
STAGE="${OUT}/${TOP}"

# PyPI distributions provided by OpenBSD ports (excluded from the bundle) -- must
# match RUN_DEPENDS in the port Makefile.  Their transitive C/Rust builders
# (pydantic-core, greenlet, cffi, MarkupSafe, ...) are provided by those ports.
PORT_PROVIDED="aiohttp alembic annotated-types argon2-cffi Babel bcrypt cffi \
cryptography gevent greenlet Jinja2 Mako MarkupSafe Pillow pycparser \
pydantic pydantic-core PyYAML regex reportlab SQLAlchemy websockets zope.event \
zope.interface"

# Deliberately NOT shipped.  The Makefile's "Offline build model" block explains
# the INVARIANT these serve (the bundle must stay 100% pure-Python so one
# distfile works on every OpenBSD/python combination); it does not, and did not,
# carry a per-package rationale, so that lives here next to the list it explains.
#
#   opentelemetry-exporter-otlp  compiled (grpcio).  NOTE: otel_config.py imports
#                                the whole OpenTelemetry stack in ONE try/except,
#                                so dropping this also disables the Prometheus
#                                exporter and all instrumentation, which ARE
#                                bundled.  Guarded (TELEMETRY_AVAILABLE=False),
#                                so no crash -- but it degrades further than
#                                intended.
#   geoip2 / maxminddb           compiled.  geolocation_service.py imports geoip2
#                                lazily inside try/except and falls back to
#                                ipapi.co.
#   httptools / ujson / watchfiles  compiled uvicorn speedups; uvicorn falls back
#                                to its pure-Python h11 parser and stat-based
#                                reload.  Not imported by our code at all.
#
# python3-saml: pulls lxml AND xmlsec, both compiled.  OpenBSD packages the
# xmlsec C library but NOT a py3-xmlsec binding (checked against the 7.9 package
# index), so pip falls back to building from source and dies on the missing
# libxml2/libxslt headers -- and even if it built, the resulting .so would trip
# the pure-Python assertion below.  This is already the expected outcome: the
# Pro+ external_idp_engine treats `onelogin` as an OPTIONAL dependency for
# exactly this reason ("no OpenBSD/NetBSD build") and imports it lazily inside
# the SAML call paths, so OIDC/LDAP external IdPs keep working here and only
# SAML 2.0 is unavailable.
#
# webauthn (passkeys, 2026-12-22): py_webauthn needs cbor2, and cbor2 6.x is a
# C extension with no pure-Python fallback (py_webauthn 3.x needs cbor2>=6.1),
# and OpenBSD has no py3-cbor2 port.  backend/services/passkey_service.py
# imports py_webauthn inside try/except: without it the server runs and
# reports passkeys as unavailable ("library_missing") instead of failing.
OMIT="opentelemetry-exporter-otlp geoip2 maxminddb httptools ujson watchfiles \
python3-saml webauthn"

# The dep ports, pkg_add'd so the venv sees them satisfied.
# py3-regex (devel/py-regex): asset-tag scheme matching needs regex's timeout
# (Phase 23.2), and it is compiled -- pip-bundling it tripped the pure-Python
# check below and failed the v3.11.0.3 release.  7.8 has 2025.9.18, 7.9 has
# 2026.1.15; both satisfy requirements-prod's regex>=2024.11.6.
PKGS="py3-alembic py3-sqlalchemy py3-babel py3-gevent py3-pydantic py3-Pillow \
py3-websockets py3-reportlab py3-argon2-cffi py3-bcrypt py3-cryptography \
py3-yaml py3-aiohttp py3-jinja2 py3-regex"

echo "=== Installing dependency ports (so the venv skips them) ==="
# Retried: a mirror that drops one download mid-handshake ("ftp: TLS
# handshake failure: handshake failed: unexpected EOF") fails every package
# that needs it, and failed the v3.12.0.21 release (2026-11-01).  pkg_add -I
# keeps what is already installed, so each try fetches only what is missing.
tries=0
# shellcheck disable=SC2086
until pkg_add -I ${PKGS}; do
  tries=$((tries + 1))
  if [ "$tries" -ge 4 ]; then
    echo "pkg_add failed 4 times; giving up" >&2
    exit 1
  fi
  echo "pkg_add failed (try $tries of 4); trying again in 30 seconds" >&2
  sleep 30
done

rm -rf "$STAGE"
mkdir -p "$STAGE/pip-packages" "$STAGE/frontend"

echo "=== Building the pure-Python pip bundle ==="
excl=$(echo "$PORT_PROVIDED $OMIT" | tr -s ' ' | tr ' ' '|')
grep -viE "^($excl)( |>|<|=|!|~|;|\[|$)" "$SRC/requirements-prod.txt" \
	| sed -E 's/psycopg\[binary\]/psycopg/' > "${OUT}/pip-bundle.txt"
echo "--- bundle list ---"; grep -vE '^[[:space:]]*#|^[[:space:]]*$' "${OUT}/pip-bundle.txt"

rm -rf "${OUT}/bldvenv"
python3 -m venv --system-site-packages "${OUT}/bldvenv"
# Hash-pinned (ROADMAP 28.28): every package pip adds is held to
# requirements-lock.txt's version and SHA-256 (pip checks it on download)
# through a constraints file of the lock less what the ports installed,
# which stay as before -- unless pip has to replace one (py3-idna 3.19 is
# older than requirements-prod.txt's idna floor): a dry run against the
# plain pins finds those, and they keep their pin.  pip honors hashes in
# constraints from 26 on, hence the pinned pip first.  pip accepts a file
# matching either digest, so what it will install is downloaded first (a dry
# run's report names exactly those, not the ports' packages), held to BOTH
# digests by requirements_lock.py verify, and installed from that folder.
BPY="${OUT}/bldvenv/bin/python"
PYTHONNOUSERSITE=1 "$BPY" -m pip install --no-cache-dir \
	--require-hashes -r "$SRC/requirements-lock-pip.txt"
PYTHONNOUSERSITE=1 "$BPY" -I "$SRC/scripts/requirements_lock.py" not-installed --plain \
	"${OUT}/pip-pins-plain.txt" "$SRC/requirements-lock.txt"
PYTHONNOUSERSITE=1 "$BPY" -m pip install --no-cache-dir --dry-run --quiet \
	--report "${OUT}/pip-report.json" -c "${OUT}/pip-pins-plain.txt" \
	-r "${OUT}/pip-bundle.txt"
PYTHONNOUSERSITE=1 "$BPY" -I "$SRC/scripts/requirements_lock.py" not-installed \
	--report "${OUT}/pip-report.json" "${OUT}/pip-constraints.txt" "$SRC/requirements-lock.txt"
PYTHONNOUSERSITE=1 "$BPY" -m pip install --no-cache-dir --dry-run --quiet \
	--report "${OUT}/pip-install.json" \
	--require-hashes -c "${OUT}/pip-constraints.txt" -r "${OUT}/pip-bundle.txt"
PYTHONNOUSERSITE=1 "$BPY" -I -c '
import json, sys
for item in json.load(open(sys.argv[1]))["install"]:
    meta = item["metadata"]
    print(meta["name"] + "==" + meta["version"])
' "${OUT}/pip-install.json" > "${OUT}/pip-install.txt"
rm -rf "${OUT}/pip-pinned"
PYTHONNOUSERSITE=1 "$BPY" -m pip download --no-cache-dir --no-deps \
	--require-hashes -c "${OUT}/pip-constraints.txt" \
	-d "${OUT}/pip-pinned" -r "${OUT}/pip-install.txt"
PYTHONNOUSERSITE=1 "$BPY" -I "$SRC/scripts/requirements_lock.py" verify \
	"${OUT}/pip-pinned" "$SRC/requirements-lock.txt"
PYTHONNOUSERSITE=1 "$BPY" -m pip install --no-cache-dir --no-index \
	--find-links "${OUT}/pip-pinned" \
	--require-hashes -c "${OUT}/pip-constraints.txt" -r "${OUT}/pip-bundle.txt"
cp -R "${OUT}/bldvenv/lib/python"*/site-packages/* "$STAGE/pip-packages/"
( cd "$STAGE/pip-packages" && rm -rf pip pip-*.dist-info wheel wheel-*.dist-info \
	_distutils_hack distutils-precedence.pth 2>/dev/null ) || true
find "$STAGE/pip-packages" -type d \( -name '__pycache__' -o -name '*.libs' \) \
	-exec rm -rf {} + 2>/dev/null || true

# The bundle MUST stay pure-Python so one distfile serves every version.
if find "$STAGE/pip-packages" -name '*.so' | grep -q .; then
	echo "ERROR: compiled .so found in the pip bundle:" >&2
	find "$STAGE/pip-packages" -name '*.so' >&2
	exit 1
fi

# The compiled PostgreSQL driver (Phase 22): psycopg-c's SOURCE, for the
# port to compile at build time against that release's libpq (see do-build in
# the Makefile).  The pure-Python psycopg above loads libpq through ctypes --
# measured on t480, a 5k-agent storm drained ~1,900 messages in 20 minutes
# with it and ~11,000 with psycopg-c.  Source, not a wheel: the distfile
# stays one-size-fits-all, and the sdist carries the generated C (no Cython
# needed to build it).
PSYV=$("${OUT}/bldvenv/bin/python" -c 'import importlib.metadata as m; print(m.version("psycopg"))')
echo "=== Bundling psycopg-c ${PSYV} source ==="
rm -rf "${OUT}/psycopg-c-src"
# Hash-pinned (ROADMAP 28.28): installer/bsd-python/runtime-extras.txt pins
# it for the BSD runtimes, to PyPI's SHA-256 and our SHA-512, at psycopg's
# version (tests/test_bsd_python_runtime.py), and requirements_lock.py
# sources fetches it and checks both.  Not `pip download`: pip prepares the
# sdist's metadata, which for psycopg-c runs pg_config -- absent on the CI VM,
# so the v3.10.0.0 release build failed there.  Only the port's compile step
# (do-build) needs pg_config.
EXTRAS="$SRC/installer/bsd-python/runtime-extras.txt"
PSYC=$(sed -n 's/^psycopg-c==\([^ ]*\) .*/\1/p' "$EXTRAS")
if [ "$PSYC" != "$PSYV" ]; then
	echo "ERROR: installer/bsd-python/runtime-extras.txt pins psycopg-c ${PSYC}, psycopg is ${PSYV}." >&2
	echo "1. Move the psycopg-c pin to ${PSYV} (the file's header says how)." >&2
	exit 1
fi
PYTHONNOUSERSITE=1 "$BPY" -I "$SRC/scripts/requirements_lock.py" sources \
	"${OUT}/psycopg-c-src" "${OUT}/psycopg-c-plain.txt" "$EXTRAS"
mkdir -p "$STAGE/psycopg-c"
# (OpenBSD tar has no --strip-components: extract, then copy the top dir.)
( cd "${OUT}/psycopg-c-src" && tar xzf psycopg_c-*.tar.gz )
cp -R "${OUT}"/psycopg-c-src/psycopg_c-*/. "$STAGE/psycopg-c/"
test -f "$STAGE/psycopg-c/pyproject.toml" || { echo "ERROR: psycopg-c source not staged" >&2; exit 1; }

echo "=== Staging backend source + built frontend ==="
for d in backend alembic scripts installer sbom canary; do
	[ -d "$SRC/$d" ] && cp -R "$SRC/$d" "$STAGE/"
done
for f in alembic.ini requirements-prod.txt README.md LICENSE sysmanage.yaml.example; do
	[ -f "$SRC/$f" ] && cp "$SRC/$f" "$STAGE/"
done
cp -R "$SRC/frontend/dist" "$STAGE/frontend/dist"
# Stamp the version so backend.__version__ resolves at runtime.
printf '__version__ = "%s"\n' "$VERSION" > "$STAGE/backend/__init__.py"

echo "=== Creating ${TOP}.tar.gz ==="
( cd "$OUT" && tar czf "${TOP}.tar.gz" "$TOP" )
ls -lh "${OUT}/${TOP}.tar.gz"
echo "Done."
