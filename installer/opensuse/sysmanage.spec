Name:           sysmanage
Version:        3.16.1.66
Release:        1
Summary:        Centralized system management server with web-based interface

License:        AGPL-3.0-only
URL:            https://sysmanage.org
Source0:        %{name}-%{version}.tar.gz
Source1:        %{name}-vendor-%{version}.tar.gz

# Disable debug package generation (no debug symbols in Python bytecode)
%global debug_package %{nil}
%global _enable_debug_package 0
# No /usr/lib/.build-id links: the bundled virtualenv carries the same PyPI
# wheels (aiohttp, frozenlist, bcrypt ...) as the agent package, so both
# claimed the same build-id paths and the second package refused to install
# beside the first (server + agent on one EL9 host, found 2026-12-10).
%global _build_id_links none
%global __os_install_post /usr/lib/rpm/brp-compress %{nil}

# Disable automatic Python dependency generation
# We manually specify the SUSE python (3.11 or 3.13, below) in Requires
%global __requires_exclude ^python\\(abi\\)
# Exclude the bundled venv from BOTH auto Provides and Requires scanning.
# The vendored wheels (cryptography, Pillow, psycopg, …) ship private
# copies of libssl/libcrypto/libjpeg/libtiff/etc. with mangled sonames
# (e.g. libcrypto-ea28cefb.so.1.1); RPM's auto-dep generator would emit
# Requires on those phantom sonames that nothing provides, making the RPM
# uninstallable via zypper.  The prior %{_libdir}/sysmanage/venv pattern
# never matched -- the real install path is /opt/sysmanage/.venv.
# The pinned Python (ROADMAP 28.18), where the package carries one, is
# private too: its libpython is no system requirement or provide.
%global __requires_exclude_from ^/opt/sysmanage/(python|\\.venv)/.*$
%global __provides_exclude_from ^/opt/sysmanage/(python|\\.venv)/.*$

# The %%systemd_* scriptlet macros come from systemd-rpm-macros (systemd on
# openEuler), which the GitHub release jobs' rpmbuild on Ubuntu does not
# have: every released RPM up to 3.16.1.22 carried them as LITERAL lines
# ("%%systemd_postun_with_restart: not found"), so an upgrade never restarted
# the server onto its new code and venv, and an erase never stopped it
# (found 2026-12-26 on a Rocky 9.9 upgrade lab).  Where the build host lacks
# them, these portable equivalents are used; a native build keeps its own.
%if 0%{!?systemd_post:1}
%define systemd_post() if [ $1 -eq 1 ] && [ -d /run/systemd/system ]; then systemctl --no-reload preset %{?*} >/dev/null 2>&1 || :; fi
%endif
%if 0%{!?systemd_preun:1}
%define systemd_preun() if [ $1 -eq 0 ] && [ -d /run/systemd/system ]; then systemctl --no-reload disable --now %{?*} >/dev/null 2>&1 || :; fi
%endif
%if 0%{!?systemd_postun:1}
%define systemd_postun() if [ $1 -ge 1 ] && [ -d /run/systemd/system ]; then systemctl daemon-reload >/dev/null 2>&1 || :; fi
%endif
%if 0%{!?systemd_postun_with_restart:1}
%define systemd_postun_with_restart() if [ $1 -ge 1 ] && [ -d /run/systemd/system ]; then systemctl daemon-reload >/dev/null 2>&1 || :; systemctl try-restart %{?*} >/dev/null 2>&1 || :; fi
%endif

# SLE 15 SP7 and Tumbleweed carry python311; Leap 16 and SLES 16 ship
# Python 3.13 only, so python311 is unresolvable there.
%if 0%{?suse_version}
%if 0%{?suse_version} >= 1600 && 0%{?suse_version} < 1699
%global suse_python python313
%global suse_python_bin python3.13
%else
%global suse_python python311
%global suse_python_bin python3.11
%endif
%global suse_pyyaml %{suse_python}-PyYAML
%global suse_psycopg %{suse_python}-psycopg
%else
# Not SUSE: openEuler 24.03 LTS, built by the same OBS project (ROADMAP
# 28.25, repository openEuler_24.03), where python3 is 3.11.
%global suse_python python3
%global suse_python_bin python3
%global suse_pyyaml python3-pyyaml
%endif

BuildRequires:  %{suse_python}-devel
BuildRequires:  %{suse_python}-pip
%if 0%{?suse_version}
BuildRequires:  systemd-rpm-macros
%else
# openEuler carries the %%systemd_* macros in systemd itself (there is no
# systemd-rpm-macros package; checked against the 24.03 LTS repository
# on 2026-12-14).
BuildRequires:  systemd
%endif
BuildRequires:  libffi-devel
BuildRequires:  gcc
BuildRequires:  rust
BuildRequires:  cargo

Requires:       %{suse_python}
Requires:       %{suse_python}-pip
Requires:       systemd
Requires:       nginx
Requires:       postgresql-server >= 12
Requires(pre):  shadow
Requires(post): systemd
Requires(preun): systemd
Requires(postun): systemd
%ifarch ppc64le s390x
# The wheels CI compiled for these processors (linux_<arch>, unlike PyPI's
# manylinux ones) link SYSTEM libraries, and the venv is excluded from the
# automatic dependencies (__requires_exclude_from above): named here, by
# soname, as debian/rules computes wheels:Depends for the .deb.
Requires:       libxmlsec1.so.1()(64bit)
Requires:       libxmlsec1-openssl.so.1()(64bit)
Requires:       libltdl.so.7()(64bit)
Requires:       libxml2.so.2()(64bit)
Requires:       libxslt.so.1()(64bit)
Requires:       libexslt.so.0()(64bit)
Requires:       libjpeg.so.8()(64bit)
Requires:       libfreetype.so.6()(64bit)
Requires:       libz.so.1()(64bit)
Requires:       libssl.so.3()(64bit)
Requires:       libcrypto.so.3()(64bit)
%endif

# The outside watcher (Phase 22.9) -- best on another machine, so only
# suggested here.
Suggests:       %{name}-canary = %{version}-%{release}

%description
SysManage is a comprehensive centralized system management server with a
modern web-based interface. It provides:
 * Agent management and monitoring
 * System metrics and health monitoring
 * Comprehensive reporting system with PDF generation
 * JWT-based authentication with mTLS security
 * Multi-user management system with RBAC
 * Package inventory and updates
 * Certificate management
 * Real-time WebSocket communication
 * Cross-platform support (Linux, Windows, macOS, FreeBSD, OpenBSD)

The server runs as a systemd service and communicates with SysManage agents
deployed across your infrastructure to provide centralized management.

%package canary
Summary:        Outside watcher for a SysManage server
BuildArch:      noarch
Requires:       %{suse_python}
Requires:       %{suse_pyyaml}
# openEuler 24.03 packages only psycopg2 (python3-psycopg2), not the
# psycopg 3 the canary imports; there the database checks report
# "psycopg is not installed" until it is added with pip.
%if 0%{?suse_version}
Recommends:     %{suse_psycopg}
%endif
Requires(pre):  shadow
Requires(post): systemd
Requires(preun): systemd
Requires(postun): systemd

%description canary
sysmanage-canary checks a SysManage server from the outside -- the web
console, the backend API, the database, the network, and whether agents are
still reporting -- and sends email when something stops working (Phase 22.9).
It runs as its own service and user with its own configuration
(/etc/sysmanage-canary.yaml), on a system Python, so it keeps working when the
server, its virtualenv or its database has failed.  It can run on the server
itself or, better, on another machine.

%prep
%autosetup -n %{name}-%{version}
# Extract vendor tarball for offline pip installation
tar -xzf %{SOURCE1} -C %{_builddir}

%build
# No compile step (Python app w/ pre-built frontend), but stamp the package
# version into backend/__init__.py so backend.__version__ resolves at runtime
# (server-info + federation "Reported version" show it instead of "unknown").
printf '__version__ = "%s"\n' "%{version}" > backend/__init__.py

%install
# Create directory structure
install -d %{buildroot}/opt/sysmanage
install -d %{buildroot}/etc/sysmanage
install -d %{buildroot}/var/lib/sysmanage
install -d %{buildroot}/var/log/sysmanage

# Copy backend application files
cp -r backend %{buildroot}/opt/sysmanage/
# pqnative's C sources and build.py make the BSD packages' module only; a
# Linux package never compiles them (rpmlint: devel-file-in-non-devel-package).
rm -rf %{buildroot}/opt/sysmanage/backend/security/pqnative/vendor
rm -f %{buildroot}/opt/sysmanage/backend/security/pqnative/*.c %{buildroot}/opt/sysmanage/backend/security/pqnative/build.py
cp -r alembic %{buildroot}/opt/sysmanage/
install -m 644 alembic.ini %{buildroot}/opt/sysmanage/
install -m 644 requirements.txt %{buildroot}/opt/sysmanage/
install -m 644 requirements-prod.txt %{buildroot}/opt/sysmanage/
install -m 644 requirements-lock.txt %{buildroot}/opt/sysmanage/
cp -r config %{buildroot}/opt/sysmanage/
cp -r scripts %{buildroot}/opt/sysmanage/
# sysmanage-migrate and sysmanage-provision-bootstrap on PATH: they run
# the scripts with the venv (a bare system python3 has no alembic).
mkdir -p %{buildroot}/usr/bin
ln -sf /opt/sysmanage/scripts/sysmanage-migrate %{buildroot}/usr/bin/sysmanage-migrate
ln -sf /opt/sysmanage/scripts/sysmanage-provision-bootstrap %{buildroot}/usr/bin/sysmanage-provision-bootstrap
ln -sf /opt/sysmanage/scripts/sysmanage-move-server-scope-secrets %{buildroot}/usr/bin/sysmanage-move-server-scope-secrets

# Air-gap bundle dispatcher template -- buildAirGapBundle.sh (in scripts/)
# resolves this relative to itself (../installer/airgap-bundle/install.sh),
# so it must be packaged alongside scripts/ or every bundle build dies at
# the "dispatcher template not found" preflight.
install -d %{buildroot}/opt/sysmanage/installer/airgap-bundle
install -m 0755 installer/airgap-bundle/install.sh %{buildroot}/opt/sysmanage/installer/airgap-bundle/install.sh

# Copy frontend static files
install -d %{buildroot}/opt/sysmanage/frontend
cp -r frontend/dist %{buildroot}/opt/sysmanage/frontend/
cp -r frontend/public %{buildroot}/opt/sysmanage/frontend/

# Create virtualenv and install Python dependencies from vendor tarball (offline)
# python3.11 or python3.13 on SUSE (suse_python above), python3 elsewhere --
# when it links OpenSSL 3.5+, so the server's outbound connections negotiate
# post-quantum key exchange (ROADMAP 28.18).  Otherwise (SLE 15's python311,
# openEuler's python3: OpenSSL 3.0-3.2) the package carries the pinned Python
# (3.12, OpenSSL 3.5) in /opt/sysmanage/python, from the vendor tarball's
# python/ (OBS builds have no network) with its cp312 wheels.  With no
# archive there, the system Python is used and the build log says so.
# The venv's interpreter link must name a Python the installed system has.
# The release builds this RPM on Ubuntu, where python3 is a toolcache copy
# (/opt/hostedtoolcache/...): its venv pointed there and the server could not
# start on any SUSE machine (3.16.1.22, lab 2026-12-23).  A builder whose
# interpreter is not the system's /usr/bin one bundles the pinned Python.
SM_BUILD_PYTHON=%{suse_python_bin}
# Compared resolved: rpmbuild's PATH can put /bin first, and on a merged
# /usr (Leap 16, Tumbleweed, openEuler) /bin/python3.13 IS /usr/bin/python3.13,
# which this test took for a foreign interpreter (rpmbuild lab, 2026-12-28).
if [ "$(readlink -f "$(command -v %{suse_python_bin} 2>/dev/null)")" != "$(readlink -f /usr/bin/%{suse_python_bin})" ]; then
    SM_BUILD_PYTHON=/nonexistent/python-not-on-the-target
fi
%ifarch ppc64le s390x
# PyPI has no wheels at the locked versions for part of the lock on these
# processors (bcrypt, Pillow, xmlsec, argon2-cffi-bindings ...; cryptography,
# lxml and MarkupSafe on s390x too), and OBS has no network: Leap 16 died at
# "No matching distribution found for aiohttp" (2026-12-24).  The vendor
# tarball's <arch>-wheels-<set>/ are the sets CI built for them
# (riscv64-wheels.yml), for the pinned Python 3.12: bundle it on every
# release, whatever the system's own Python can do.  The set must match the
# target's own libraries: xmlsec built against Ubuntu jammy's libxmlsec1
# does not load with Leap 16's, which is built without MD5 ("undefined
# symbol: xmlSecOpenSSLTransformRsaMd5GetKlass", s390x lab, 2026-12-28), so
# Leap 16 / SLES 16 take the set built on Leap 16, SLE 15 the jammy one.
SM_BUILD_PYTHON=/nonexistent/wheels-are-for-the-pinned-python
%endif
SYSMANAGE_PYTHON=$(SYSMANAGE_PYTHON_BUNDLE=%{_builddir}/vendor/python \
    /bin/sh installer/python/install-python-linux.sh \
    --prefix %{buildroot}/opt/sysmanage/python --python "$SM_BUILD_PYTHON") \
    || SYSMANAGE_PYTHON=%{suse_python_bin}
# The pinned Python records clang and llvm-ar as its tools.
export CC="${CC:-gcc}" CXX="${CXX:-g++}" AR="${AR:-ar}"
"$SYSMANAGE_PYTHON" -m venv %{buildroot}/opt/sysmanage/.venv
"%{buildroot}/opt/sysmanage/.venv/bin/python3" -I -c "import ssl; print('Server TLS library:', ssl.OPENSSL_VERSION)"
# Python 3.13+ venvs write a .gitignore (rpmlint: version-control-internal-file).
rm -f %{buildroot}/opt/sysmanage/.venv/.gitignore
# Install from vendor directory (offline installation - no network required),
# hash-pinned (ROADMAP 28.28): the release checked every vendored file
# against both digests of requirements-lock.txt, and pip holds each to it.
%ifarch ppc64le s390x
# The wheels CI built have no published digest: the lock with their SHA-256
# and SHA-512 added (as the .deb's debian/rules does), and a wheel that is
# not a locked project at its locked version fails the build here.  Only
# this processor's set, which is complete: PyPI's wheels among it keep their
# published digests.
%if 0%{?suse_version} >= 1600
SM_WHEELS=%{_builddir}/vendor/%{_arch}-wheels-leap16
%else
SM_WHEELS=%{_builddir}/vendor/%{_arch}-wheels-jammy
%endif
test -n "$(find "$SM_WHEELS" -name '*.whl' 2>/dev/null)" || \
    { echo "$SM_WHEELS is empty: the release's build-riscv64-wheels job made no such %{_arch} wheels" >&2; exit 1; }
"%{buildroot}/opt/sysmanage/.venv/bin/python3" -I scripts/requirements_lock.py local-lock "$SM_WHEELS" \
    %{_builddir}/requirements-lock-wheels.txt requirements-lock.txt
%{buildroot}/opt/sysmanage/.venv/bin/pip install --require-hashes --no-index --find-links="$SM_WHEELS" -r %{_builddir}/requirements-lock-wheels.txt
%else
%{buildroot}/opt/sysmanage/.venv/bin/pip install --require-hashes --no-index --find-links=%{_builddir}/vendor -r requirements-lock.txt
%endif

# Fix virtualenv paths to use final installation directory instead of buildroot
sed -i 's|%{buildroot}||g' %{buildroot}/opt/sysmanage/.venv/pyvenv.cfg
# Also fix any hardcoded paths in activation scripts
find %{buildroot}/opt/sysmanage/.venv/bin -type f -exec sed -i 's|%{buildroot}||g' {} \;
# ...and the interpreter links, which point into the build root when the
# venv was made from the pinned Python (rpmbuild refuses those).
for link in %{buildroot}/opt/sysmanage/.venv/bin/python*; do
    target=$(readlink "$link") || continue
    case "$target" in %{buildroot}/*) ln -sfn "${target#%{buildroot}}" "$link";; esac
done

# Install example config
install -m 644 installer/opensuse/sysmanage.yaml.example %{buildroot}/etc/sysmanage/

# Install systemd service
install -d %{buildroot}/usr/lib/systemd/system
install -m 644 installer/opensuse/sysmanage.service %{buildroot}/usr/lib/systemd/system/

# The restart watcher behind "Restart SysManage now" in the UI: the path unit
# waits for the request file the server writes, the one-shot runs the
# root-owned helper, which restarts sysmanage from outside its process tree.
install -m 644 installer/restart-helper/sysmanage-restart.path %{buildroot}/usr/lib/systemd/system/
install -m 644 installer/restart-helper/sysmanage-restart.service %{buildroot}/usr/lib/systemd/system/
install -d %{buildroot}/usr/sbin
install -m 755 installer/restart-helper/sysmanage-restart-helper.sh %{buildroot}/usr/sbin/sysmanage-restart-helper

# Install OpenBAO config + init/unseal one-shot (secrets broker -- see
# docs/planning/openbao-deployment-and-airgap.md)
# The template + install helper live in a root-owned SysManage path; the
# helper copies the template to /etc/openbao/openbao.hcl (a file of the
# openbao package) at posttrans time -- never package-owned here.
install -d %{buildroot}/usr/share/sysmanage/openbao
install -m 644 installer/openbao/openbao.hcl %{buildroot}/usr/share/sysmanage/openbao/openbao.hcl
install -m 755 installer/openbao/install-openbao-linux.sh %{buildroot}/usr/share/sysmanage/openbao/install-openbao-linux.sh
install -m 644 installer/openbao/sysmanage-openbao-init.service %{buildroot}/usr/lib/systemd/system/

# Install nginx configuration
install -d %{buildroot}/etc/nginx/conf.d
install -m 644 installer/opensuse/sysmanage-nginx.conf %{buildroot}/etc/nginx/conf.d/

# Install SBOM (Software Bill of Materials) if present.  The directory is
# made either way: an empty %files -f list is an error to rpm 4.18
# (openEuler 24.03: "Empty %files file .../sbom-files.list", 2026-12-21),
# and the OBS source tarball carries no sbom/.
install -d %{buildroot}/usr/share/doc/sysmanage/sbom
[ -f sbom/backend-sbom.json ] && install -m 644 sbom/backend-sbom.json %{buildroot}/usr/share/doc/sysmanage/sbom/ || true
[ -f sbom/frontend-sbom.json ] && install -m 644 sbom/frontend-sbom.json %{buildroot}/usr/share/doc/sysmanage/sbom/ || true

# The SBOM file list: the two directories always, the files when present.
echo "%dir /usr/share/doc/sysmanage" > %{_builddir}/sbom-files.list
echo "%dir /usr/share/doc/sysmanage/sbom" >> %{_builddir}/sbom-files.list
find %{buildroot}/usr/share/doc/sysmanage/sbom -type f | \
    sed "s|%{buildroot}||g" >> %{_builddir}/sbom-files.list

# sysmanage-canary (Phase 22.9): its own library, launcher, unit and example.
install -d %{buildroot}/usr/lib/sysmanage-canary %{buildroot}/usr/share/sysmanage-canary %{buildroot}/usr/bin
cp -r canary/sysmanage_canary %{buildroot}/usr/lib/sysmanage-canary/
install -m 755 canary/bin/sysmanage-canary %{buildroot}/usr/bin/sysmanage-canary
install -d %{buildroot}/usr/lib/systemd/system
install -m 644 canary/service/sysmanage-canary.service %{buildroot}/usr/lib/systemd/system/
install -m 644 canary/sysmanage-canary.yaml.example %{buildroot}/usr/share/sysmanage-canary/

%pre
# Create sysmanage user if it doesn't exist
if ! getent passwd sysmanage >/dev/null; then
    useradd --system --user-group --home-dir /nonexistent --no-create-home \
        --shell /sbin/nologin --comment "SysManage Server" sysmanage
fi
exit 0

%post
# Ownership (2026-12-08): root owns everything root runs or reads as
# configuration; the service account owns only what it writes.  The
# install tree, its Python and .venv were the service's (chown -R) while
# root ran code from them -- the OpenBAO unseal helper on every start,
# this script's Python steps on every upgrade -- and root wrote the
# OpenBAO token into the service's /etc/sysmanage, through any link
# placed there.  Either let code running as sysmanage become root.  The
# server writes only /var/lib/sysmanage, /var/log/sysmanage and its
# agent CA in /etc/sysmanage/certs.  Re-run on every upgrade, so an
# existing install is put right too.
chown -R root:root /opt/sysmanage
chmod -R go-w /opt/sysmanage
chown -R sysmanage:sysmanage /var/lib/sysmanage
chown -R sysmanage:sysmanage /var/log/sysmanage
chown -R root:sysmanage /etc/sysmanage
chmod -R go-w /etc/sysmanage
install -d -o sysmanage -g sysmanage -m 0750 /etc/sysmanage/certs
chown -R sysmanage:sysmanage /etc/sysmanage/certs
if [ -f /etc/sysmanage.yaml ]; then
    chown root:sysmanage /etc/sysmanage.yaml
fi

# Set proper permissions
chmod 755 /opt/sysmanage
chmod 755 /var/lib/sysmanage
chmod 755 /var/log/sysmanage
chmod 750 /etc/sysmanage

# SELinux (enforcing by default on EL, and on openSUSE Tumbleweed): nginx
# may not connect to the backend on 127.0.0.1:8080 (http_cache_port_t), so
# every page and agent call was a 502 on a fresh install (Rocky 9.9 lab,
# 2026-12-10).  httpd_can_network_relay is the boolean meant for a reverse
# proxy; it allows only the HTTP port types, not any port.
if command -v selinuxenabled >/dev/null 2>&1 && selinuxenabled; then
    setsebool -P httpd_can_network_relay 1 || \
        echo "WARNING: could not set the SELinux boolean httpd_can_network_relay; nginx cannot reach SysManage until it is set: setsebool -P httpd_can_network_relay 1"
fi

# Note: The virtualenv is already installed in the install section
# We don't need to recreate it here
# The venv paths have been fixed during build to point to /opt/sysmanage

# The helpers below run as root: PYTHONDONTWRITEBYTECODE keeps them from
# writing .pyc files into the venv (OBS fails the build on that filelist
# change).
# Create config file if it doesn't exist
if [ ! -f /etc/sysmanage.yaml ]; then
    cp /etc/sysmanage/sysmanage.yaml.example /etc/sysmanage.yaml
    chown root:sysmanage /etc/sysmanage.yaml
    chmod 640 /etc/sysmanage.yaml
    # Generate this install's secrets (Lucky 13 #12): jwt_secret, password_salt and
    # the recovery admin password -- only in a config just created from the example.
    ( cd /opt/sysmanage && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m backend.config.install_secrets --apply /etc/sysmanage.yaml ) || true
fi
# Size the database connection pool for THIS machine (Phase 22.2): adds a
# commented database_pool block only if the config has none -- an
# administrator's own values are never touched.
( cd /opt/sysmanage && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m backend.persistence.pool_sizing --apply /etc/sysmanage.yaml ) || true

# Configure nginx
# BEGIN GENERATED TLS PREFLIGHT - edit scripts/render_nginx_configs.py
# Which nginx serves SysManage (28.18): sysmanage-nginx where it is
# installed (this OS's own nginx cannot offer post-quantum key exchange),
# else the system's.
sm_nginx=nginx
sm_reload='systemctl reload nginx'
if [ -x '/usr/lib/sysmanage-nginx/sbin/nginx' ]; then
    sm_nginx='/usr/lib/sysmanage-nginx/sbin/nginx -c /etc/sysmanage-nginx/nginx.conf'
    sm_reload='systemctl reload sysmanage-nginx'
fi
sm_have_nginx=0
if [ -x '/usr/lib/sysmanage-nginx/sbin/nginx' ] || command -v nginx >/dev/null 2>&1; then sm_have_nginx=1; fi
# Where nginx listens (2026-12-11): `http2 on;` only when every nginx that
# may read this site has it (1.25.1+) -- a system nginx still serves it until
# sysmanage-nginx takes the ports -- else the listen-line flag, which every
# nginx since 1.9.5 reads.  No nginx yet: the form every nginx reads.
sm_h2=listen
for sm_bin in nginx '/usr/lib/sysmanage-nginx/sbin/nginx'; do
    command -v "$sm_bin" >/dev/null 2>&1 || continue
    sm_v=$("$sm_bin" -v 2>&1 | sed -n -E 's|.*nginx/([0-9]+)[.]([0-9]+)[.]([0-9]+).*|\1 \2 \3|p')
    if [ -n "$sm_v" ] && echo "$sm_v" | awk '{ exit !($1 > 1 || ($1 == 1 && ($2 > 25 || ($2 == 25 && $3 >= 1)))) }'; then
        [ "$sm_h2" = old ] || sm_h2=on
    else
        sm_h2=old
    fi
done
mkdir -p "$(dirname '/etc/sysmanage/nginx/tls-listen.conf')"
if [ "$sm_h2" = on ]; then
    printf '%%s\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \
        'listen 443 ssl;' 'listen [::]:443 ssl;' 'http2 on;' > '/etc/sysmanage/nginx/tls-listen.conf'
else
    printf '%%s\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \
        'listen 443 ssl http2;' 'listen [::]:443 ssl http2;' > '/etc/sysmanage/nginx/tls-listen.conf'
fi
# The certificate (2026-12-11): written ONCE, then the admin's.  An upgrade
# starts from the paths the site file names, so taking the packaged site file
# later keeps the site's own certificate.
sm_cert_re='s/^[[:space:]]*ssl_certificate[[:space:]]+([^;[:space:]]+);.*/\1/p'
sm_key_re='s/^[[:space:]]*ssl_certificate_key[[:space:]]+([^;[:space:]]+);.*/\1/p'
if [ ! -f '/etc/sysmanage/nginx/tls-certificate.conf' ]; then
    sm_crt=$(sed -n -E "$sm_cert_re" '/etc/nginx/conf.d/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
    sm_key=$(sed -n -E "$sm_key_re" '/etc/nginx/conf.d/sysmanage-nginx.conf' 2>/dev/null | head -n 1)
    if [ -z "$sm_crt" ] || [ -z "$sm_key" ]; then
        sm_crt='/etc/sysmanage/tls/server.crt'
        sm_key='/etc/sysmanage/tls/server.key'
    fi
    mkdir -p "$(dirname '/etc/sysmanage/nginx/tls-certificate.conf')"
    printf '%%s\n' '# Your TLS certificate for SysManage.  The package wrote this file once' \
        '# and never changes it again: point these two lines at your certificate.' \
        "ssl_certificate     $sm_crt;" "ssl_certificate_key $sm_key;" > '/etc/sysmanage/nginx/tls-certificate.conf'
fi
sm_crt=$(sed -n -E "$sm_cert_re" '/etc/sysmanage/nginx/tls-certificate.conf' 2>/dev/null | head -n 1)
sm_key=$(sed -n -E "$sm_key_re" '/etc/sysmanage/nginx/tls-certificate.conf' 2>/dev/null | head -n 1)
[ -n "$sm_crt" ] || sm_crt='/etc/sysmanage/tls/server.crt'
[ -n "$sm_key" ] || sm_key='/etc/sysmanage/tls/server.key'
# nginx's proxy secret (2026-12-22): nginx sends it on every request it
# proxies, and the server believes X-SSL-Client-Cert (agent certificates)
# and X-Forwarded-For only from a request carrying it -- any local process
# can reach the server's loopback port, only root and the service can read
# this file.  Made once, then kept.
sm_pa='/etc/sysmanage/nginx/agent-mtls-proxy-auth.conf'
if ! grep -Eq '^set [$]sysmanage_proxy_auth "[0-9a-f]{64}";$' "$sm_pa" 2>/dev/null; then
    mkdir -p "$(dirname "$sm_pa")" || true
    sm_pa_hex=$(od -An -N32 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')
    if [ "${#sm_pa_hex}" -eq 64 ] && (umask 077 && printf '%%s\n' \
        '# Written by the SysManage package: the nginx proxy secret.  Keep it private.' \
        "set \$sysmanage_proxy_auth \"$sm_pa_hex\";" > "$sm_pa.new") && mv -f "$sm_pa.new" "$sm_pa"; then
        echo '[OK] nginx proxy secret created.'
    else
        rm -f "$sm_pa.new" || true
        echo '[!] Could not create the nginx proxy secret: agent certificates are ignored until it exists.'
    fi
fi
if [ -f "$sm_pa" ]; then
    # /etc/group first: a lookup of a group that does not exist can wait on a
    # network directory (seen on a workstation: getent hung on systemd-userdbd).
    if grep -q '^sysmanage:' /etc/group 2>/dev/null && chgrp sysmanage "$sm_pa" 2>/dev/null; then
        chmod 0640 "$sm_pa" || true
    else
        chmod 0600 "$sm_pa" || true
    fi
fi
# The packaged site file sends the proxy secret (2026-12-23): add only what
# is missing; a second run changes nothing.
sm_site='/etc/nginx/conf.d/sysmanage-nginx.conf'
if [ -f "$sm_site" ] && [ ! -L "$sm_site" ] && grep -q 'X-SSL-Client-Cert' "$sm_site" 2>/dev/null \
    && grep -Eq '^[[:space:]]*include[[:space:]][^;#]*agent-mtls[*][.]conf' "$sm_site" 2>/dev/null; then
    sm_bk_dir="$(dirname "$sm_pa")/site-backups"
    sm_needset=1
    if grep -Eq '^[[:space:]]*set[[:space:]]+[$]sysmanage_proxy_auth[[:space:]]' "$sm_site" 2>/dev/null; then sm_needset=0; fi
    if mkdir -p "$sm_bk_dir" 2>/dev/null && awk -v needset="$sm_needset" 'function n(s, c,   k, i) { k = 0; for (i = 1; i <= length(s); i++) if (substr(s, i, 1) == c) k++; return k }
function lead(s,   t) { t = s; sub(/[^ \t].*$/, "", t); return t }
{
    code = $0; sub(/#.*$/, "", code)
    if (needset && code ~ /^[ \t]*include[ \t][^;]*agent-mtls[*][.]conf[ \t]*;/) {
        print lead($0) "set $sysmanage_proxy_auth \"\";"; needset = 0
    }
    if (code ~ /X-SysManage-Proxy-Auth/) pend = 0
    closes = n(code, "}")
    if (pend && closes > 0 && depth - closes < pdepth) {
        print pind "proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;"; pend = 0
    }
    print
    depth += n(code, "{") - closes
    if (code ~ /^[ \t]*proxy_set_header[ \t]+X-SSL-Client-Cert[ \t]/) { pend = 1; pdepth = depth; pind = lead($0) }
}
' "$sm_site" > "$sm_bk_dir/.new" 2>/dev/null; then
        # cksum, not cmp: cmp is diffutils, absent from minimal EL systems,
        # where every upgrade then rewrote the file (Rocky 9, 2026-12-23).
        if [ "$(cksum < "$sm_bk_dir/.new")" = "$(cksum < "$sm_site")" ]; then
            rm -f "$sm_bk_dir/.new" || true
        else
            sm_t_before=1
            if [ "$sm_have_nginx" = 1 ] && ! $sm_nginx -t >/dev/null 2>&1; then sm_t_before=0; fi
            sm_bk="$sm_bk_dir/$(basename "$sm_site").bak-$(date +%%Y%%m%%d%%H%%M%%S)-proxy-auth"
            # cat > keeps the file's owner, mode and inode (and any symlink to it).
            if cp -p "$sm_site" "$sm_bk" && cat "$sm_bk_dir/.new" > "$sm_site"; then
                if [ "$sm_have_nginx" = 1 ] && [ "$sm_t_before" = 1 ] && ! $sm_nginx -t >/dev/null 2>&1; then
                    cat "$sm_bk" > "$sm_site" || true
                    echo "[!] $sm_site: nginx refused the proxy secret lines, so the file was put back as it was."
                    echo "    Add them by hand (see the packaged site file), then reload nginx."
                else
                    echo "[OK] $sm_site now sends the proxy secret (your old copy: $sm_bk)."
                fi
            else
                echo "[!] Could not update $sm_site (your old copy, if made: $sm_bk)."
            fi
            rm -f "$sm_bk_dir/.new" || true
        fi
    else
        rm -f "$sm_bk_dir/.new" 2>/dev/null || true
    fi
fi
if [ -f '/etc/nginx/conf.d/sysmanage-nginx.conf' ] && ! grep -q 'X-SysManage-Proxy-Auth' '/etc/nginx/conf.d/sysmanage-nginx.conf' 2>/dev/null; then
    echo '[!] /etc/nginx/conf.d/sysmanage-nginx.conf does not send the proxy secret, so the server now'
    echo '    IGNORES agent certificates: with agent certificates Enforced, hosts that'
    echo '    have one are refused.  Add to each proxied location (/api/ and /ws):'
    echo '        proxy_set_header X-SysManage-Proxy-Auth $sysmanage_proxy_auth;'
    echo '    (or take the packaged site file), then reload nginx.'
fi
if [ -f '/etc/sysmanage/certs/ca.crt' ] && [ ! -f '/etc/sysmanage/nginx/agent-mtls.conf' ] && [ "$sm_have_nginx" = 1 ]; then
    # Agent mutual TLS: ask agents for their client certificate, advertising
    # only the SysManage CA (browsers are never prompted).  Kept only if nginx
    # accepts it, so a bad CA file can never stop nginx from starting.
    mkdir -p "$(dirname '/etc/sysmanage/nginx/agent-mtls.conf')"
    printf '%%s\n' '# Written by the SysManage package: agent mutual TLS.' \
        'ssl_verify_client optional_no_ca;' \
        'ssl_client_certificate /etc/sysmanage/certs/ca.crt;' > '/etc/sysmanage/nginx/agent-mtls.conf'
    if $sm_nginx -t >/dev/null 2>&1; then
        echo '[OK] nginx will ask agents for their client certificates.'
    else
        # Removed only when IT is what nginx rejects: a fresh install fails
        # the test for want of a TLS certificate, and dropping the snippet
        # then left it out until the next upgrade.
        mv -f '/etc/sysmanage/nginx/agent-mtls.conf' '/etc/sysmanage/nginx/agent-mtls.conf.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '/etc/sysmanage/nginx/agent-mtls.conf.try'
            echo '[!] Agent certificate settings left out of nginx for now.'
        else
            mv -f '/etc/sysmanage/nginx/agent-mtls.conf.try' '/etc/sysmanage/nginx/agent-mtls.conf'
        fi
    fi
fi
if [ "$sm_have_nginx" = 1 ]; then
    # Post-quantum (28.18): tell each agent which key exchange its connection
    # negotiated, so the server can list the hosts still on classical key
    # exchange.  Rewritten on every upgrade through the agent-mtls include
    # every installed configuration already has -- no hand edit, ever.  Kept
    # only if nginx accepts it (nginx before 1.21.5 has no $ssl_curve, and a
    # fresh install has no certificate yet); a rejected rewrite puts the
    # previous copy back, and the next upgrade tries again.
    mkdir -p "$(dirname '/etc/sysmanage/nginx/agent-mtls-tls-group.conf')"
    if [ -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf' ]; then cp -p '/etc/sysmanage/nginx/agent-mtls-tls-group.conf' '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'; fi
    printf '%%s\n' '# Written by the SysManage package (rewritten on upgrade): post-quantum.' \
        'add_header X-SysManage-TLS-Group $ssl_curve always;' \
        'set $sysmanage_pq_required "";' \
        'if (-f "/var/lib/sysmanage/tls/post-quantum-required") { set $sysmanage_pq_required "r"; }' \
        'add_header X-SysManage-PQ-Required $sysmanage_pq_required always;' \
        'set $sysmanage_pq_classical "c";' \
        'if ($ssl_curve ~* "mlkem|^0x11e[bcd]$") { set $sysmanage_pq_classical ""; }' \
        'set $sysmanage_pq_agent "";' \
        'if ($uri ~ "^/(api/agent/|api/(v1/)?host/register|ws(/|$))") { set $sysmanage_pq_agent "a"; }' \
        'set $sysmanage_pq_pass "";' \
        'if ($uri ~ "^/(pq-browser|airgap-repo|airgap-tools)/") { set $sysmanage_pq_pass "p"; }' \
        'set $sysmanage_pq_gate "$sysmanage_pq_required$sysmanage_pq_classical$sysmanage_pq_agent$sysmanage_pq_pass";' \
        'if ($sysmanage_pq_gate = "rca") { rewrite ^ /api/agent/pq-refused?path=$uri? last; }' \
        'set $sysmanage_pq_lang "en";' \
        'if ($http_accept_language ~ "^(ar|de|es|fr|hi|it|ja|ko|nl|pt|ru)") { set $sysmanage_pq_lang $1; }' \
        'if ($http_accept_language ~* "^zh") { set $sysmanage_pq_lang "zh_CN"; }' \
        'if ($http_accept_language ~* "^zh-(tw|hk|mo|hant)") { set $sysmanage_pq_lang "zh_TW"; }' \
        'if ($sysmanage_pq_gate = "rc") { return 302 /pq-browser/$sysmanage_pq_lang.html; }' \
        'set $sysmanage_pq_require "";' \
        'if ($uri ~ "^/api/(v1/)?security/post-quantum/require") { set $sysmanage_pq_require "q"; }' \
        'set $sysmanage_pq_gate "$sysmanage_pq_require$sysmanage_pq_classical";' \
        'if ($sysmanage_pq_gate = "qc") { return 426 "Your browser connected with classical key exchange: use a current browser to require post-quantum.\n"; }' > '/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
    if $sm_nginx -t >/dev/null 2>&1; then
        rm -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'
        # A graceful reload, here: the one below runs only when the
        # certificate sits at the packaged path, and many sites keep theirs
        # elsewhere (certbot's live directory, for one).
        $sm_reload >/dev/null 2>&1 || true
    else
        # Is it THIS file nginx rejects?  Test without it.  A fresh install
        # fails for want of a TLS certificate, and dropping the snippet then
        # left a new server with no key-exchange report and no enforcement
        # until its next upgrade (found on FreeBSD 15, 2026-12-10).
        mv -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf' '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try'
        if $sm_nginx -t >/dev/null 2>&1; then
            rm -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try'
            if [ -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev' ]; then
                mv -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev' '/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
            else
                echo '[!] Key-exchange report for agents left out of nginx for now.'
            fi
        else
            # Something else (the certificate) fails: keep the new snippet.
            mv -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.try' '/etc/sysmanage/nginx/agent-mtls-tls-group.conf'
            rm -f '/etc/sysmanage/nginx/agent-mtls-tls-group.conf.prev'
        fi
    fi
fi
if [ "$sm_have_nginx" = 1 ]; then
    # Post-quantum (28.18): can this nginx offer X25519MLKEM768 at all?
    pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*running with ((OpenSSL|LibreSSL) [0-9.]+).*/\1/p' | head -n 1)
    [ -n "$pq_tls" ] || pq_tls=$($sm_nginx -V 2>&1 | sed -n -E 's/.*built with ((OpenSSL|LibreSSL) [0-9.]+).*/\1/p' | head -n 1)
    case "$pq_tls" in
        "OpenSSL 3."[5-9]*|"OpenSSL 3."[1-9][0-9]*|"OpenSSL "[4-9]*|"LibreSSL 4."[3-9]*|"LibreSSL "[5-9]*)
            echo "[OK] nginx can offer post-quantum key exchange ($pq_tls)." ;;
        "")
            echo "[!] Could not tell which TLS library nginx uses ($sm_nginx -V)." ;;
        *)
            echo "[!] nginx uses $pq_tls: it CANNOT offer post-quantum key exchange."
            echo '    Every connection stays classical until the operating system or nginx'
            echo '    is upgraded to OpenSSL 3.5+ (or LibreSSL 4.3+).  See the POST-QUANTUM install notes.'
            if [ 'yes' = yes ]; then
                echo '    Or install the sysmanage-nginx package from this release (nginx with'
                echo '    OpenSSL 3.5): it takes ports 80 and 443 when this nginx serves only SysManage.'
            fi ;;
    esac
fi
if [ ! -f "$sm_crt" ] || [ ! -f "$sm_key" ]; then
    echo ''
    echo '[!] TLS certificate NOT FOUND - nginx will refuse to start.'
    echo "    expected: $sm_crt"
    echo "              $sm_key"
    echo '    (named in /etc/sysmanage/nginx/tls-certificate.conf)'
    echo '    Install them (see the TLS section above), then run:'
    echo "        $sm_nginx -t && $sm_reload"
    echo '    nginx was left alone, so anything already serving keeps serving.'
elif [ "$sm_have_nginx" != 1 ]; then
    echo '[!] nginx is not installed; SysManage serves the console through it.'
elif $sm_nginx -t >/dev/null 2>&1; then
    $sm_reload >/dev/null 2>&1 || true
    echo '[OK] nginx configuration is valid; reloaded.'
else
    echo '[!] nginx REJECTED the configuration:'
    $sm_nginx -t 2>&1 | sed 's/^/      /'
fi
if [ -x '/usr/lib/sysmanage-nginx/libexec/takeover.sh' ] && [ -f "$sm_crt" ]; then
    # sysmanage-nginx installed before this server, or before its
    # certificate: it takes ports 80 and 443 now (once only; a no-op after).
    '/usr/lib/sysmanage-nginx/libexec/takeover.sh' start || true
fi
# END GENERATED TLS PREFLIGHT

# Enable the service (but don't start it yet - user needs to configure first)
%if 0%{?suse_version}
%service_add_post sysmanage.service
%service_add_post sysmanage-openbao-init.service
%service_add_post sysmanage-restart.path sysmanage-restart.service
%else
%systemd_post sysmanage.service
%systemd_post sysmanage-openbao-init.service
%endif
# The restart watcher ("Restart SysManage now"): enabled and started on
# every install; it does nothing until the server writes a request.
if [ -d /run/systemd/system ]; then
    systemctl enable --now sysmanage-restart.path >/dev/null 2>&1 || true
fi

echo ""
echo "=========================================="
echo "SysManage Server installation complete!"
echo "=========================================="
echo ""
echo "[!] IMPORTANT: Configuration Required"
echo ""
echo "Before starting SysManage, you MUST configure:"
echo ""
echo "1. PostgreSQL Database Connection"
echo "   --------------------------------"
echo "   SysManage requires a PostgreSQL database (version 12+)."
echo "   The database can be on this server or a remote host."
echo ""
echo "   To set up a local database:"
echo "     sudo zypper install postgresql-server postgresql-contrib"
echo "     sudo systemctl enable --now postgresql"
echo "     sudo -u postgres createuser sysmanage"
echo "     sudo -u postgres createdb sysmanage -O sysmanage"
echo "     sudo -u postgres psql -c \"ALTER USER sysmanage WITH PASSWORD 'your-password';\""
echo ""
echo "2. Configuration File"
echo "   ------------------"
echo "   Edit: /etc/sysmanage.yaml"
echo ""
echo "   Use the online configuration builder at:"
echo "   https://sysmanage.org/config-builder.html"
echo ""
echo "3. Database Initialization"
echo "   -----------------------"
echo "   Run database migrations (control-plane chains + every tenant database):"
echo "     sudo sysmanage-migrate"
echo ""
# BEGIN GENERATED TLS MESSAGE - edit scripts/render_nginx_configs.py
echo '====================================================================='
echo 'TLS CERTIFICATE - REQUIRED BEFORE THE SERVER WILL SERVE ANYTHING'
echo '====================================================================='
echo 'SysManage serves everything on port 443, and nginx will REFUSE TO START'
echo 'until a certificate is in place.  That is deliberate: a management console'
echo 'must not come up in cleartext because a certificate was missing, and a'
echo 'certificate a package generated for you is one no agent would trust anyway'
echo '(agents verify by default).'
echo ''
echo 'Install your certificate and private key at:'
echo '  /etc/sysmanage/tls/server.crt'
echo '  /etc/sysmanage/tls/server.key'
echo ''
echo 'Or point nginx somewhere else by editing these two lines in:'
echo '  /etc/sysmanage/nginx/tls-certificate.conf'
echo ''
echo '  ssl_certificate     /etc/sysmanage/tls/server.crt;'
echo '  ssl_certificate_key /etc/sysmanage/tls/server.key;'
echo ''
echo 'Getting a certificate:'
echo '  certbot certonly --standalone -d your-server.example.com'
echo '  (then point the two lines above at /etc/letsencrypt/live/<name>/'
echo '   fullchain.pem and privkey.pem)'
echo ''
echo 'Check it before starting:'
echo '  nginx -t'
echo ''
echo 'Agents then need outbound 443 to this host and nothing else.  If you are'
echo 'only developing, set `dev_mode: true` in the server configuration instead:'
echo 'that skips nginx entirely and serves the UI and API directly.'
echo ''
echo '====================================================================='
echo 'POST-QUANTUM KEY EXCHANGE - FINISHING THE MOVE'
echo '====================================================================='
echo 'Traffic recorded today can be decrypted once a large quantum computer'
echo 'exists, unless its key exchange was post-quantum.  SysManage starts out'
echo 'ALLOWING classical connections, so no agent is cut off by an upgrade, and'
echo 'warns on every page until every host is post-quantum.  To finish:'
echo ''
echo '1. Check that this server can offer it:'
echo '     nginx -V'
echo '   It needs OpenSSL 3.5 or later (or LibreSSL 4.3 or later).  An older one'
echo '   cannot offer post-quantum key exchange to anyone: upgrade the operating'
echo '   system or nginx first.  The check below says which this host has.'
echo '2. Upgrade the agents until the Key exchange column in the Hosts list says'
echo '   Post-quantum for every host and the warning banner turns green.'
echo '3. Settings -> Configuration -> Refuse classical connections.  Do it from a'
echo '   current browser: the server refuses the change from a classical one.'
# END GENERATED TLS MESSAGE
echo ''
echo "4. Start the Services"
echo "   ------------------"
echo "     sudo systemctl start sysmanage"
echo "     sudo systemctl enable sysmanage"
echo ""
echo "5. Access the Web Interface"
echo "   ------------------------"
echo "   https://your-server/"
echo ""
echo "   The API and the agent WebSocket share this same origin under /api,"
echo "   so 443 is the only port to open. The backend on 8080 is loopback-only."
echo ""
echo "   nginx is configured to serve the frontend on port 3000"
echo "   and proxy API requests to the backend on port 8080"
echo ""
echo "Log files: /var/log/sysmanage/"
echo ""

# An upgrade of a running server: migrate before %%postun restarts it onto the
# new code (2026-12-12: a server whose databases are behind its code fails
# every page -- "column host.agent_pq_key does not exist" on production after
# a patch run upgraded it).  The migrations are additive and idempotent
# (expand-contract), so the old server keeps working meanwhile.  Opt out by
# creating /etc/sysmanage/no-auto-migrate.
if [ "$1" -ge 2 ] && systemctl is-active --quiet sysmanage.service 2>/dev/null; then
    # %%posttrans restarts it onto the new code and environment (below).
    systemctl show -p MainPID --value sysmanage.service > /run/sysmanage-rpm-upgrade.pid 2>/dev/null || :
    if [ -f /etc/sysmanage/no-auto-migrate ]; then
        rm -f /run/sysmanage-rpm-upgrade.pid
        echo "[!] /etc/sysmanage/no-auto-migrate: databases NOT migrated.  Run: sudo sysmanage-migrate"
        echo "    then restart the server: sudo systemctl restart sysmanage"
    elif /usr/bin/sysmanage-migrate; then
        echo "[OK] Databases migrated for the new version."
    else
        echo "[!] The migration FAILED; the server shows which databases are behind."
        echo "    Fix the cause, then run: sudo sysmanage-migrate"
    fi
fi


%posttrans
# An upgraded running server is restarted onto its new code and its new
# Python environment (%%post rebuilt .venv, perhaps on another interpreter,
# under the running process).  The old package's %%postun should have done
# it, but released RPMs built without the systemd macros never did (see the
# top of this file).  A restart already made (the server's PID changed) or
# still queued by systemd's own trigger (the needs-restart marker) is not
# repeated.
if [ -f /run/sysmanage-rpm-upgrade.pid ]; then
    sm_old_pid=$(cat /run/sysmanage-rpm-upgrade.pid)
    rm -f /run/sysmanage-rpm-upgrade.pid
    systemctl daemon-reload >/dev/null 2>&1 || :
    # openSUSE's DISABLE_RESTART_ON_UPDATE=yes (/etc/sysconfig/services) is
    # the administrator saying no restarts on update: honored here too.
    if grep -qs '^DISABLE_RESTART_ON_UPDATE="\?yes' /etc/sysconfig/services; then
        echo "[!] DISABLE_RESTART_ON_UPDATE=yes: restart the server yourself: sudo systemctl restart sysmanage"
    elif [ "$(systemctl show -p MainPID --value sysmanage.service 2>/dev/null)" = "$sm_old_pid" ] &&
        ! systemctl show -p Markers --value sysmanage.service 2>/dev/null | grep -q needs-restart; then
        if systemctl restart sysmanage.service >/dev/null 2>&1; then
            echo "[OK] SysManage restarted on the new version."
        else
            echo "[!] SysManage did not restart: sudo systemctl restart sysmanage"
        fi
    fi
fi

# ---------------------------------------------------------------
# OpenBAO (secrets broker) -- install + configure + initialize/unseal.
#
# Runs in posttrans, not post: on an upgrade from a package version that
# owned /etc/openbao/openbao.hcl, rpm erases the old version's files AFTER
# the new post, so only here is the final state of that file known.
#
# The shared helper (/usr/share/sysmanage/openbao/install-openbao-linux.sh,
# also used by the deb) keeps an installed `bao`, else uses a package bundled
# under /opt/sysmanage/installer/openbao/ (air-gap), else downloads the
# pinned OpenBAO release .rpm from GitHub and verifies its sha256 against
# the release's checksums-linux.txt.  rpm holds its database lock until the
# transaction ends, so the helper stages the verified .rpm now and installs
# it from a detached job once this transaction is done; it then puts
# SysManage's config at /etc/openbao/openbao.hcl and starts + unseals
# OpenBAO.  If no OpenBAO can be had it says so loudly and makes sure the
# server is not left waiting on a dead local vault -- but never fails this
# install.
#
# /etc/openbao/openbao.hcl is NOT a file of this package any more (the
# openbao package owns it; shipping it too was a file conflict).  On an
# upgrade from a version that shipped it as config(noreplace), rpm removes
# an unedited copy and saves an edited one as openbao.hcl.rpmsave.  The
# helper restores a SysManage .rpmsave to openbao.hcl (operator edits
# survive) and otherwise installs the SysManage template.
# ---------------------------------------------------------------
if [ -f /usr/share/sysmanage/openbao/install-openbao-linux.sh ]; then
    /bin/sh /usr/share/sysmanage/openbao/install-openbao-linux.sh --format rpm postinst || true
fi

%preun
%if 0%{?suse_version}
%service_del_preun sysmanage.service
%service_del_preun sysmanage-openbao-init.service
%service_del_preun sysmanage-restart.path sysmanage-restart.service
%else
%systemd_preun sysmanage.service
%systemd_preun sysmanage-openbao-init.service
%endif
if [ $1 -eq 0 ]; then
    systemctl disable --now sysmanage-restart.path >/dev/null 2>&1 || true
fi

%postun
%if 0%{?suse_version}
%service_del_postun sysmanage.service
%service_del_postun sysmanage-openbao-init.service
%service_del_postun sysmanage-restart.path sysmanage-restart.service
%else
%systemd_postun sysmanage.service
%systemd_postun sysmanage-openbao-init.service
%endif

# On erase, KEEP the configuration and state.  RPM has no "purge": this
# used to rm -rf /etc/sysmanage and /var/lib/sysmanage on every removal,
# which destroyed the agents' CA, the server's TLS key and its OpenBAO token
# -- a removal to reinstall or to move between packages lost the server's
# identity, and every agent had to re-enroll (found 2026-11-05; Debian only
# deletes on an explicit purge).  Say how to remove them on purpose instead.
if [ $1 -eq 0 ]; then
    echo "SysManage removed.  Configuration and data were kept:"
    echo "  /etc/sysmanage (CA, TLS, OpenBAO token)  /var/lib/sysmanage  /var/log/sysmanage"
    echo "To delete them too:  rm -rf /etc/sysmanage /var/lib/sysmanage /var/log/sysmanage && userdel sysmanage"
fi

%files -f %{_builddir}/sbom-files.list
%license LICENSE
%doc README.md
/opt/sysmanage/
/usr/bin/sysmanage-migrate
/usr/bin/sysmanage-provision-bootstrap
/usr/bin/sysmanage-move-server-scope-secrets
/etc/sysmanage/
%dir /var/lib/sysmanage
%dir /var/log/sysmanage
/usr/lib/systemd/system/sysmanage.service
/usr/lib/systemd/system/sysmanage-openbao-init.service
/usr/lib/systemd/system/sysmanage-restart.path
/usr/lib/systemd/system/sysmanage-restart.service
/usr/sbin/sysmanage-restart-helper
%dir /usr/share/sysmanage
/usr/share/sysmanage/openbao/
%dir /etc/nginx
%dir /etc/nginx/conf.d
%config(noreplace) /etc/nginx/conf.d/sysmanage-nginx.conf

%pre canary
getent group sysmanage-canary >/dev/null || groupadd -r sysmanage-canary
getent passwd sysmanage-canary >/dev/null || \
    useradd -r -g sysmanage-canary -d /nonexistent -s /sbin/nologin \
        -c "SysManage canary" sysmanage-canary
exit 0

%post canary
# The configuration holds passwords: the canary user only, mode 0600; never
# overwritten -- the administrator edits it.  Not enabled until configured.
if [ ! -e /etc/sysmanage-canary.yaml ]; then
    install -m 0600 -o sysmanage-canary -g sysmanage-canary \
        /usr/share/sysmanage-canary/sysmanage-canary.yaml.example /etc/sysmanage-canary.yaml
    echo "sysmanage-canary: edit /etc/sysmanage-canary.yaml, check it with"
    echo "  sudo -u sysmanage-canary sysmanage-canary --check-config"
    echo "then start it: sudo systemctl enable --now sysmanage-canary"
fi
%systemd_post sysmanage-canary.service

%preun canary
%systemd_preun sysmanage-canary.service

%postun canary
%systemd_postun_with_restart sysmanage-canary.service

%files canary
/usr/lib/sysmanage-canary/
/usr/bin/sysmanage-canary
/usr/lib/systemd/system/sysmanage-canary.service
/usr/share/sysmanage-canary/

%changelog
* Tue Oct 29 2024 Bryan Everly <bryan@theeverlys.com> - 0.9.0-1
- Initial RPM release
- Support for OpenSUSE Leap and Tumbleweed
- Web-based management interface
- PostgreSQL database backend
- nginx reverse proxy configuration
- Comprehensive reporting system with PDF generation
- Software Bill of Materials (SBOM) included
