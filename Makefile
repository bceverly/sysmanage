# SysManage Server Makefile
# Provides testing and linting for Python backend and TypeScript frontend

.PHONY: install-psycopg-c lint-license-headers lint-license-headers-fix lint-test-constraints test-lucky13 check-black check-msi-guids provision-bootstrap migrate-tenants check-migrations test test-python test-vite test-ui test-playwright test-e2e test-performance lint lint-python lint-typescript lint-css lint-css-fix security security-full security-python security-frontend security-secrets security-semgrep security-upgrades sonarqube-scan install-sonar-scanner sonarqube-update-install clean build setup install-dev migrate help start stop start-openbao stop-openbao status-openbao start-telemetry stop-telemetry status-telemetry installer installer-deb installer-alpine installer-freebsd installer-macos installer-macos-canary installer-msi installer-msi-x64 installer-msi-arm64 installer-msi-all sbom snap snap-clean snap-install snap-uninstall deploy-check-deps checksums release-notes deploy-launchpad deploy-obs deploy-copr deploy-snap deploy-docs-repo release-local translate translate-dry translate-check scan-test-logs scan-logs

# Default target
help:
	@echo "SysManage Server - Available targets:"
	@echo "  make start         - Start SysManage server + OpenBAO (auto-detects shell/platform)"
	@echo "  make stop          - Stop SysManage server + OpenBAO (auto-detects shell/platform)"
	@echo "  make test          - Run all tests (Python + TypeScript + UI integration + Performance)"
	@echo "  make test-python   - Run Python backend tests only"
	@echo "  make scan-test-logs - Run the Python tests with logs captured, then scan the logs for secrets"
	@echo "  make test-vite     - Run Vite/TypeScript frontend tests only"
	@echo "  make test-ui       - Run Selenium UI tests (BSD fallback only)"
	@echo "  make test-e2e      - Run frontend E2E tests (Playwright TypeScript)"
	@echo "  make test-performance - Run Artillery load tests"
	@echo "  make test-lucky13     - MITRE 'Lucky 13' unforgivable-vulnerability checks (also in make security)"
	@echo "  make test-security-regression - every fixed security finding's test (tests/security_regression)"
	@echo "  make fuzz             - deep fuzz of the agent message door, parsers and validators"
	@echo "  make lint          - Run all linters (Python + TypeScript)"
	@echo "  make lint-license-headers - Copyright + license header on every source file"
	@echo "  make lint-license-headers-fix - Add missing headers / bump a stale year"
	@echo "  make lint-python   - Run Python linting only"
	@echo "  make lint-typescript - Run TypeScript linting only"
	@echo "  make security      - Run comprehensive security analysis (all tools)"
	@echo "  make security-full - Run comprehensive security analysis (all tools)"
	@echo "  make security-python - Run Python security scanning (Bandit + Safety)"
	@echo "  make security-frontend - Run frontend security scanning (ESLint)"
	@echo "  make security-secrets - Run secrets detection"
	@echo "  make security-upgrades - Check for security package upgrades"
	@echo "  make sonarqube-scan - Run SonarQube/SonarCloud analysis"
	@echo "  make install-sonar-scanner - Install SonarQube scanner locally"
	@echo "  make sonarqube-update-install - Update native local SonarQube server (systemd) + scanner CLI to latest"
	@echo "  make setup         - Install development dependencies"
	@echo "  make clean         - Clean test artifacts and cache"
	@echo "  make build         - Build frontend for production"
	@echo "  make install-dev   - Install all development tools (includes Playwright + WebDriver + MSW for testing)"
	@echo "  make install-psycopg-c - (BSDs) build just the compiled PostgreSQL driver, not the whole install-dev"
	@echo "  make migrate       - Run database migrations (alembic upgrade head)"
	@echo "  make check-test-models - Check test model synchronization between conftest files"
	@echo ""
	@echo "Packaging targets:"
	@echo "  make installer         - Build installer package (auto-detects platform)"
	@echo "  make installer-deb     - Build Ubuntu/Debian .deb package (explicit)"
	@echo "  make installer-alpine  - Build Alpine .apk packages via Docker (explicit)"
	@echo "  make installer-rpm-centos - Build CentOS/RHEL/Fedora .rpm package (explicit)"
	@echo "  make installer-rpm-opensuse - Build OpenSUSE/SLES .rpm package with vendor deps (explicit)"
	@echo "  make installer-openbsd - Build OpenBSD port tarball (explicit)"
	@echo "  make snap              - Build Snap package (strict confinement, core22, Python 3.10)"
	@echo "  make snap-clean        - Clean snap build artifacts"
	@echo "  make snap-install      - Install snap package locally for testing"
	@echo "  make snap-uninstall    - Uninstall snap package"
	@echo "  make sbom              - Generate Software Bill of Materials (CycloneDX format)"
	@echo ""
	@echo "Deploy targets (local build & publish):"
	@echo "  make deploy-check-deps - Verify deployment tools are installed"
	@echo "  make checksums         - Generate SHA256 checksums for packages in installer/dist/"
	@echo "  make release-notes     - Generate release notes markdown"
	@echo "  make deploy-launchpad  - Build & upload source packages to Launchpad PPA"
	@echo "  make deploy-obs        - Upload to openSUSE Build Service"
	@echo "  make deploy-copr       - Build SRPM & upload to Fedora Copr"
	@echo "  make deploy-snap       - Build and publish snap to Snap Store"
	@echo "  make deploy-docs-repo  - Stage packages into local sysmanage-docs repo"
	@echo "  make release-local     - Full release pipeline with interactive confirmation"
	@echo ""
	@echo "OpenBAO (Vault) targets:"
	@echo "  make start-openbao - Start OpenBAO development server only"
	@echo "  make stop-openbao  - Stop OpenBAO development server only"
	@echo "  make status-openbao - Check OpenBAO server status"
	@echo ""
	@echo "Telemetry/Observability targets:"
	@echo "  make status-telemetry  - Check telemetry services status"
	@echo "  Note: Telemetry services are automatically started/stopped with 'make start/stop'"
	@echo "  Note: Telemetry stack is automatically installed with 'make install-dev'"
	@echo ""
	@echo ""
	@echo "Release & versioning:"
	@echo "  make release           - Cut a release: bump version markers, lint, commit, tag, push."
	@echo "                           CI builds the installers from the pushed tag."
	@echo "                           Auto-increments the last component (3.5.1.26 -> 3.5.1.27)."
	@echo "                           New series: make release VERSION=3.6.0.0  (4 parts required)"
	@echo "                           Refuses to run on a dirty tree or with untracked source."
	@echo "                           Flags: DRY_RUN=1 YES=1 SKIP_LINT=1 MSG=... ALLOW_DIRTY=1 ALLOW_UNTRACKED=1"
	@echo "  make force-release     - make release without `make lint` and past the pre-commit/pre-push hooks."
	@echo "                           Optional VERSION=x.x.x.x; CI still tests the tag before publishing."
	@echo "  make lint-version      - Check every on-disk version marker against the latest release tag"
	@echo "  make lint-version-fix  - Surgically update drifted version markers (leaves them unstaged)"
	@echo "  make release-local     - Full LOCAL release pipeline (build + publish), interactive"
	@echo ""
	@echo "i18n / translation:"
	@echo "  make i18n-fix          - THE fix-it command: seed, requeue, translate, compile, re-verify."
	@echo "                           Needs the GPU service: make i18n-fix SERVICE=http://<host>:8765"
	@echo "  make translate         - Fill empty translations from the GPU service (frontend + backend)"
	@echo "  make translate-dry     - Same, but report what WOULD be sent; writes nothing"
	@echo "  make translate-check   - Offline completeness gate: fail if any locale has gaps"
	@echo "  make i18n-validate     - Every key referenced in code exists in every locale"
	@echo "  make i18n-seed         - Add missing keys to locales, seeded with English"
	@echo "  make i18n-strip-orphans - DESTRUCTIVE: delete locale keys no longer referenced in code"
	@echo "  make i18n-complete     - Offline gate: every locale 100% translated (what CI runs)"
	@echo "  make i18n-strict       - Catch English-identical, stale and wrong-language values"
	@echo "  make i18n-verify       - Every translation proven (ledger + deterministic checks)"
	@echo "  make i18n-verify-run   - Verify unledgered translations (needs SERVICE=)"
	@echo "  make i18n-markup       - Markup/structure gate (tags and entities must survive translation)"
	@echo "  make i18n-markup-fix   - Requeue and refill values that fail the markup gate"
	@echo "  make i18n-placeholders - Placeholder integrity: {{count}} et al must be preserved"
	@echo "  make i18n-check-english - Deterministic, network-free placeholder-integrity gate"
	@echo "  make i18n-check        - Completeness gate: fails while any [TODO] string remains"
	@echo "  make i18n-extract      - Frontend: scan source for t() calls"
	@echo "  make i18n-translate    - Machine-translate via the local model"
	@echo "  make i18n-backtranslate - Round-trip QA: back-translate and flag semantic drift"
	@echo "  make i18n-sync         - Copy the shared i18n gate scripts across the four repos"
	@echo "  make i18n-sync-check   - Verify this repo's copy of the shared gate has not drifted"
	@echo "  Supply-chain defenses (supply-chain.mk):"
	@echo "  make lint-supply-chain - Hidden characters, opaque content, workflows, backdoor rules"
	@echo "  make lint-workflows    - zizmor + actionlint over .github/ (pinned, verified tools)"
	@echo "  make analyze-supply-chain - OSV-Scanner, deptry, vulture (advisory counts), mypy ratchet"
	@echo "  make types-baseline   - Rewrite mypy-baseline.txt after fixing type errors"
	@echo "  make supply-chain-sync - Copy the shared supply-chain tooling to the other repos"
	@echo "  make sync-cross-tooling - Copy the shared BSD cross-build tooling to sysmanage-agent"
	@echo "  Backend gettext (.po/.mo):"
	@echo "  make i18n-extract-backend - Scan backend _() strings into messages.pot"
	@echo "  make i18n-compile-backend - Compile .po into the runtime .mo"
	@echo "  make i18n-check-backend   - CI gate: every _() string is already in the catalog"
	@echo "  make i18n-check-coverage  - Gate backend gettext coverage"
	@echo "  make i18n-check-msgid-style - Gate the SHAPE of backend msgids"
	@echo ""
	@echo "Lint & guard targets (all run by 'make lint'):"
	@echo "  make lint-file-length  - No source file over 1000 lines (scripts/ exempt)"
	@echo "  make lint-freebsd-port - Lint the FreeBSD port skeleton, which CI never builds"
	@echo "  make clean-whitespace  - Strip trailing whitespace from Python files"
	@echo "  make format-python     - Reformat Python (black)"
	@echo "  make check-nginx-configs - The per-platform nginx configs must match the template"
	@echo "  make check-msi-guids   - WiX component GUIDs must be unique (a collision costs a release)"
	@echo "  make check-migrations  - Migrations must be expand-contract for the rolling fleet"
	@echo "  make check-engine-codes - Pro+ engine + feature codes are registered and licensable"
	@echo "  make security-semgrep  - Run Semgrep locally, matching what the pre-push hook does"
	@echo ""
	@echo "Setup, dev servers and misc:"
	@echo "  make setup-venv        - Create the .venv used by every other target"
	@echo "  make install-hooks     - Point core.hooksPath at the in-repo .githooks/"
	@echo "  make migrate-tenants   - Re-run ONLY the tenant-database fan-out"
	@echo "  make provision-bootstrap - One-time multi-tenancy provisioning bootstrap"
	@echo "  make start-telemetry / stop-telemetry - Telemetry stack (start/stop do this for you)"
	@echo "  make test-typescript   - TypeScript/React tests"
	@echo "  make test-playwright   - DEPRECATED, use make test-e2e"
	@echo "  make run-dev / stop-dev - DEPRECATED, use make start / make stop"
	@echo "  make build-grpcio-openbsd - grpcio on OpenBSD: py3-grpcio package (8.0+), else built from source"
	@echo ""
	@echo "More packaging:"
	@echo "  make installer-freebsd - Build the FreeBSD port tarball"
	@echo "  make installer-macos   - Build the macOS package"
	@echo "  make installer-macos-canary - Build the macOS sysmanage-canary package"
	@echo "  make installer-netbsd  - Build the NetBSD package"
	@echo "  make installer-msi     - Build a Windows .msi (needs Windows + WiX)"
	@echo "  make installer-msi-x64 / installer-msi-arm64 / installer-msi-all - Windows MSI per arch"
	@echo ""
	@echo "BSD users: install-dev will check for C tracer dependencies"
	@echo "  - OpenBSD: gcc-11.2.0p15, findutils (builds cffi, grpcio from source)"
	@echo "  - NetBSD: gcc13, py312-cffi"

# Virtual environment activation
VENV := .venv
# ``safety`` lives in its OWN venv (see the .safety-venv target): safety 3.8.x
# requires filelock<4.0, which held .venv on a filelock with ~40 advisories.
SAFETY_VENV := .venv-safety

# Detect OS and set paths accordingly
ifeq ($(OS),Windows_NT)
    # Pin cmd.exe so make's Windows shell is deterministic and independent of PATH.
    # (A stray sh.exe on PATH would otherwise flip make to a POSIX shell and break
    # the cmd-batch recipes below.) The Unix branch keeps the default /bin/sh.
    SHELL := cmd.exe
    .SHELLFLAGS := /c
    # Point at the venv EXPLICITLY, the same way the Unix branch does.  These
    # were a bare "python"/"pip", i.e. whatever happened to be on PATH -- so
    # every recipe ran against the venv only when the dev had activated it, and
    # against the system interpreter otherwise.  That is how ``make
    # format-python`` reported "all files unchanged" using system black 26.5.1
    # while the git hooks, which resolve .venv/Scripts/python.exe directly,
    # found no black at all and failed (2026-08-24).  A pinned formatter in
    # requirements.txt means nothing if the tool that runs it is chosen by PATH.
    #
    # NOTE the BACKSLASHES: cmd.exe cannot execute a path containing forward
    # slashes -- ".venv/Scripts/python.exe" is parsed as a command named
    # ".venv" and fails with "is not recognized".  Every other path in this
    # file uses forward slashes because make itself accepts them; these two are
    # handed to the shell as the program to run, so they cannot.
    VENV_BIN := $(VENV)\Scripts
    PYTHON := $(VENV_BIN)\python.exe
    PIP := $(VENV_BIN)\pip.exe
    SEMGREP := semgrep
    SAFETY_PY := $(SAFETY_VENV)\Scripts\python.exe
    VENV_ACTIVATE := $(VENV)/Scripts/activate
    # Native-ARM64 build-env prefix for pip: put Rust (cargo) on PATH and build
    # cryptography (no win_arm64 wheel exists for the CVE-patched pin) against a
    # STATIC vcpkg OpenSSL with a STATIC CRT, so its _rust extension carries no
    # external OpenSSL/vcruntime deps. A dynamically-linked build loads flakily
    # against this box's multi-Python PATH ("procedure could not be found"); static
    # linking makes it self-contained and deterministic. Harmless on x64 (dirs
    # absent, so cryptography just uses its prebuilt wheel).
    WIN_ARM64_ENV := set "PATH=%USERPROFILE%\.cargo\bin;%USERPROFILE%\vcpkg\installed\arm64-windows\bin;%PATH%" & set "OPENSSL_DIR=%USERPROFILE%\vcpkg\installed\arm64-windows-static" & set "OPENSSL_STATIC=1" & set "OPENSSL_NO_VENDOR=1" & set "RUSTFLAGS=-C target-feature=+crt-static" &
else
    PYTHON := $(VENV)/bin/python
    PIP := $(VENV)/bin/pip
    SEMGREP_VENV := .venv-semgrep
    SEMGREP := $(SEMGREP_VENV)/bin/semgrep
    SAFETY_PY := $(SAFETY_VENV)/bin/python
    VENV_ACTIVATE := $(VENV)/bin/activate
    # Host interpreter for the few recipes that shell out to python3 directly (SBOM,
    # update-requirements): prefer python3, else the newest versioned binary (NetBSD
    # ships only python3.13, no python3 symlink). No-op where python3 exists.
    PYTHON3 := $(shell for p in python3 python3.14 python3.13 python3.12 python3.11; do command -v $$p >/dev/null 2>&1 && { echo $$p; exit 0; }; done; echo python3)
endif

# A venv made by a Python this system no longer has -- an OS upgrade replaced
# the interpreter (OpenBSD 7.9 -> 8.0 swapped 3.13 for 3.14) -- still has a
# bin/python, but its packages sit under lib/python<old>/ and nothing imports,
# while its activate file keeps make from ever rebuilding it.  Such a venv is
# removed here (with what records its packages as installed), so the rules
# below rebuild it on this run.
ifneq ($(OS),Windows_NT)
stale_venv = $(shell d=$(1); [ -f "$$d/pyvenv.cfg" ] || exit 0; \
	cfg=$$(sed -n 's/^version[_a-z]* *= *\([0-9]*\.[0-9]*\).*/\1/p' "$$d/pyvenv.cfg" | head -1); \
	run=$$("$$d/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null); \
	if [ -z "$$run" ] || [ "$$cfg" != "$$run" ]; then echo "$$d"; fi)
STALE_VENVS := $(strip $(call stale_venv,$(VENV)) $(call stale_venv,$(SEMGREP_VENV)) $(call stale_venv,$(SAFETY_VENV)))
ifneq ($(STALE_VENVS),)
$(info [INFO] Rebuilding virtual environment(s) made by a Python this system no longer has: $(STALE_VENVS))
$(shell rm -rf $(STALE_VENVS) $(if $(filter $(SAFETY_VENV),$(STALE_VENVS)),.safety-venv))
endif
endif

# cryptography on OpenBSD is built against OpenSSL 3.5 from packages, not base
# LibreSSL: OpenBSD 8.0's LibreSSL 4.4.0 is newer than the Rust openssl-sys
# crate accepts (<= 4.3.x), and the packaged py3-cryptography (49.0.0) is older
# than the version requirements.txt pins for a CVE.  Shell prefix for a pip run.
OPENBSD_CRYPTO_ENV = { [ -d /usr/local/lib/eopenssl35 ] || doas pkg_add openssl%3.5 || \
	{ echo "[ERROR] cryptography needs OpenSSL 3.5 here. Run:  doas pkg_add openssl%3.5  then re-run make install-dev"; exit 1; }; }; \
	export OPENSSL_LIB_DIR=/usr/local/lib/eopenssl35 OPENSSL_INCLUDE_DIR=/usr/local/include/eopenssl35 \
	RUSTFLAGS="-C link-arg=-Wl,-rpath,/usr/local/lib/eopenssl35" &&

# Create or repair virtual environment
$(VENV_ACTIVATE):
	@echo "Creating/repairing virtual environment..."
ifeq ($(OS),Windows_NT)
	@if exist $(VENV) rmdir /s /q $(VENV) 2>nul || echo.
	@python -m venv $(VENV)
	@$(PYTHON) -m pip install --require-hashes -r requirements-lock-pip.txt
else
	@rm -rf $(VENV) 2>/dev/null || true
	@# The server needs Python 3.11+.  python3 first when it is new enough, then
	@# the newest versioned binary, then the bundled Python the server's helper
	@# installs (Ubuntu 22.04's python3 is 3.10).
	@py=""; for p in python3 python3.14 python3.13 python3.12 python3.11 /opt/sysmanage/python/bin/python3; do \
		command -v $$p >/dev/null 2>&1 && $$p -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null && { py=$$p; break; }; \
	done; \
	if [ -z "$$py" ]; then \
		echo "Error: the server needs Python 3.11 or newer, and none was found."; \
		echo "  1. Run:  sudo sh installer/python/install-python-linux.sh"; \
		echo "     (it installs a pinned Python 3.12 under /opt/sysmanage/python)"; \
		echo "  2. Re-run this make command."; \
		exit 1; \
	fi; \
	$$py -m venv $(VENV)
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		export TMPDIR=$$HOME/tmp && $(PYTHON) -m pip install --require-hashes -r requirements-lock-pip.txt; \
	else \
		$(PYTHON) -m pip install --require-hashes -r requirements-lock-pip.txt; \
	fi
endif

setup-venv: $(VENV_ACTIVATE)

# Activate the in-repo .githooks/ directory by pointing
# core.hooksPath at it.  Idempotent and silently no-ops when run
# outside a git working tree (e.g. from a tarball extract during
# an offline build).  install-dev calls this as its final step,
# so most contributors never invoke it directly.
install-hooks:
ifeq ($(OS),Windows_NT)
	@if exist .git ( \
		git config core.hooksPath .githooks && \
		echo [OK] Git hooks installed ^(core.hooksPath = .githooks^) \
	) else ( \
		echo [INFO] Not in a git working tree -- skipping hook install. \
	)
else
	@if git rev-parse --git-dir >/dev/null 2>&1; then \
		git config core.hooksPath .githooks; \
		chmod +x .githooks/* 2>/dev/null || true; \
		echo "[OK] Git hooks installed (core.hooksPath = .githooks)"; \
		echo "Active hooks:"; \
		ls -1 .githooks/ 2>/dev/null | grep -v '^README' | sed 's/^/  /' || true; \
	else \
		echo "[INFO] Not in a git working tree -- skipping hook install."; \
	fi
endif

# The compiled PostgreSQL driver.  psycopg[binary] wheels exist only for
# Linux, macOS and Windows x64; elsewhere plain psycopg falls back to its
# ctypes implementation, which drained ~2 messages/s in the Phase 22 OpenBSD
# storm.  Builds psycopg-c (the installed psycopg's exact version) against the
# system libpq; without a compiler or pg_config the pure-Python driver stays,
# with a warning.  Run on its own after a psycopg upgrade -- no need for the
# whole install-dev rebuild.  A no-op on Linux and macOS.
install-psycopg-c:
ifeq ($(OS),Windows_NT)
	@echo "[INFO] Windows: psycopg[binary] provides the compiled driver (x64)"
else
	@case "$$(uname -s)" in Linux|Darwin) ;; *) \
		PSYV=$$($(PYTHON) -c "import psycopg; print(psycopg.__version__)"); \
		export PATH="/usr/local/bin:/usr/pkg/bin:$$PATH"; \
		[ "$$(uname -s)" = "OpenBSD" ] && export TMPDIR=$$HOME/tmp; \
		[ "$$(uname -s)" = "NetBSD" ] && export TMPDIR=/var/tmp; \
		if command -v pg_config >/dev/null 2>&1; then \
			echo "[INFO] Building psycopg-c $$PSYV (compiled PostgreSQL driver; no wheel for this OS)..."; \
			: "Hash-pinned (ROADMAP 28.28): psycopg-c as the BSD runtimes pin it"; \
			: "(installer/bsd-python/runtime-extras.txt), its build tools as"; \
			: "requirements-lock-psycopg-c-build.txt does (pip 25.3+)."; \
			$(PYTHON) -m pip install --require-hashes -c installer/bsd-python/runtime-extras.txt \
				--build-constraint requirements-lock-psycopg-c-build.txt "psycopg-c==$$PSYV" \
				|| echo "[WARN] psycopg-c did not build (or psycopg $$PSYV is not the version installer/bsd-python/runtime-extras.txt pins); keeping the slower pure-Python driver"; \
		else \
			echo "[WARN] pg_config not found (install the PostgreSQL client package); keeping the slower pure-Python psycopg driver"; \
		fi ;; \
	esac
	@$(PYTHON) -c "import psycopg; print('[INFO] psycopg implementation:', psycopg.pq.__impl__)"
endif

# Install development dependencies
# --upgrade --upgrade-strategy eager: plain `pip install -r` leaves an installed
# package alone while it still meets its (usually unpinned) requirement, so a local
# venv kept vulnerable versions CI never sees (CI always installs fresh).  With it,
# install-dev brings every package -- transitive ones too -- to the newest allowed
# version, and `make security` (scripts/check_python_deps.py) checks the result.
install-dev: setup-venv install-hooks
	@echo "Installing Python development dependencies..."
ifeq ($(OS),Windows_NT)
	@REM Native ARM64: provision the build toolchain (MSVC ARM64 tools, Rust, vcpkg +
	@REM a native arm64 libpq) so the from-source wheels build and pure psycopg finds
	@REM libpq at runtime. Idempotent; no-ops on x64. See ROADMAP Phase 15.2.
	-@powershell -ExecutionPolicy Bypass -File scripts/provision-win-arm64.ps1
	@REM Native ARM64: grpcio has no win_arm64 wheel, so build it from source (like the
	@REM BSD branches) BEFORE the pip install, so opentelemetry-exporter-otlp resolves
	@REM against it. No-ops on x64 (prebuilt wheel) and if grpcio is already built.
	-@powershell -ExecutionPolicy Bypass -File scripts/build-grpcio-win-arm64.ps1
	@$(WIN_ARM64_ENV) $(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt
else
	@if [ "$$(uname -s)" = "Darwin" ]; then \
		echo "[INFO] macOS detected - checking for packaging tools..."; \
		command -v pkgbuild >/dev/null 2>&1 || { \
			echo "[WARNING] pkgbuild not found - install with: xcode-select --install"; \
		}; \
		command -v productbuild >/dev/null 2>&1 || { \
			echo "[WARNING] productbuild not found - install with: xcode-select --install"; \
		}; \
		if command -v pkgbuild >/dev/null 2>&1 && command -v productbuild >/dev/null 2>&1; then \
			echo "✓ All macOS packaging tools available"; \
		fi; \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "[INFO] OpenBSD detected - using ~/tmp for builds..."; \
		if ! command -v xmlsec1 >/dev/null 2>&1; then \
			echo "[INFO] Installing xmlsec (needed to build the xmlsec binding for python3-saml; pkg-config is already in OpenBSD base)..."; \
			doas pkg_add xmlsec || echo "[WARN] Could not auto-install xmlsec; if the xmlsec wheel later fails to build, run:  doas pkg_add xmlsec"; \
		fi; \
		export TMPDIR=$$HOME/tmp && \
		$(OPENBSD_CRYPTO_ENV) \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt; \
	elif [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[INFO] NetBSD detected - configuring source builds (grpcio, cryptography, lxml)..."; \
		export PATH="$$HOME/.cargo/bin:/usr/pkg/bin:$$PATH"; \
		SU=$$(command -v sudo 2>/dev/null || command -v doas 2>/dev/null); \
		if [ ! -x /usr/pkg/gcc14/bin/gcc ]; then \
			echo "[INFO] Installing gcc14 (this build sets CC=/usr/pkg/gcc14/bin/gcc)..."; \
			$$SU pkgin -y install gcc14 || $$SU pkg_add gcc14 || { \
				echo "[ERROR] Could not auto-install gcc14. Install it manually, then re-run:  doas pkgin install gcc14"; \
				exit 1; \
			}; \
		fi; \
		if ! command -v cmake >/dev/null 2>&1; then \
			echo "[INFO] Installing cmake (Pillow's pybind11 build needs it; a from-source cmake fails to bootstrap on NetBSD)..."; \
			$$SU pkgin -y install cmake || $$SU pkg_add cmake || echo "[WARN] Could not auto-install cmake; if Pillow/pybind11 fails to build, run:  doas pkgin install cmake"; \
		fi; \
		if [ ! -f /usr/pkg/include/jpeglib.h ]; then \
			echo "[INFO] Installing image libraries (jpeg/png/tiff/freetype2) for Pillow..."; \
			$$SU pkgin -y install jpeg png tiff freetype2 || $$SU pkg_add jpeg png tiff freetype2 || echo "[WARN] Could not auto-install image libs; if Pillow fails on jpeg, run:  doas pkgin install jpeg png tiff freetype2"; \
		fi; \
		if ! command -v cargo >/dev/null 2>&1; then \
			echo "[INFO] Installing Rust (needed to build cryptography/bcrypt from source)..."; \
			$$SU pkgin -y install rust || $$SU pkg_add rust || { \
				echo "[ERROR] Could not auto-install Rust. Install it manually, then re-run:  doas pkgin install rust"; \
				exit 1; \
			}; \
		fi; \
		if ! command -v xml2-config >/dev/null 2>&1; then \
			echo "[INFO] Installing libxml2/libxslt (needed to build lxml for python3-saml)..."; \
			$$SU pkgin -y install libxml2 libxslt || $$SU pkg_add libxml2 libxslt || { \
				echo "[ERROR] Could not auto-install libxml2/libxslt. Install them manually, then re-run:  doas pkgin install libxml2 libxslt"; \
				exit 1; \
			}; \
		fi; \
		if ! command -v xmlsec1 >/dev/null 2>&1; then \
			echo "[INFO] Installing xmlsec1 + pkgconf (needed to build the xmlsec binding for python3-saml)..."; \
			$$SU pkgin -y install xmlsec1 pkgconf || $$SU pkg_add xmlsec1 pkgconf || echo "[WARN] Could not auto-install xmlsec1/pkgconf; if the xmlsec wheel later fails to build, run:  doas pkgin install xmlsec1 pkgconf"; \
		fi; \
		if ! command -v chromium >/dev/null 2>&1; then \
			echo "[INFO] Installing Chromium (Selenium uses it for screenshot/UI tests; Playwright has no NetBSD build)..."; \
			$$SU pkgin -y install chromium || $$SU pkg_add chromium || echo "[WARN] Could not auto-install Chromium; screenshot/UI tests need it - run:  doas pkgin install chromium"; \
		fi; \
		if [ -d /usr/pkg/include/openssl ]; then export OPENSSL_DIR=/usr/pkg; \
		elif [ -d /usr/include/openssl ]; then export OPENSSL_DIR=/usr; fi; \
		export TMPDIR=/var/tmp && \
		export CC=/usr/pkg/gcc14/bin/gcc && \
		export CXX=/usr/pkg/gcc14/bin/g++ && \
		export CFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" && \
		export CXXFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" && \
		export LDFLAGS="-L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib -lstdc++" && \
		export LDSHARED="/usr/pkg/gcc14/bin/g++ -pthread -shared -L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib" && \
		export GRPC_PYTHON_BUILD_SYSTEM_OPENSSL=1 && \
		export GRPC_PYTHON_BUILD_SYSTEM_ZLIB=1 && \
		export GRPC_PYTHON_BUILD_SYSTEM_CARES=1 && \
		export GRPC_PYTHON_BUILD_EXT_COMPILER_JOBS=1 && \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt; \
	elif [ "$$(uname -s)" = "FreeBSD" ]; then \
		echo "[INFO] FreeBSD detected - checking for system dependencies..."; \
		PYVER=$$($(PYTHON) -c "import sys; v=sys.version_info; print(f'py{v.major}{v.minor}')"); \
		if ! $(PYTHON) -c "import _sqlite3" 2>/dev/null; then \
			echo "[INFO] Installing $${PYVER}-sqlite3 (needed by coverage/pytest-cov)..."; \
			sudo pkg install -y "$${PYVER}-sqlite3" || { \
				echo "[ERROR] Could not auto-install $${PYVER}-sqlite3. Install it manually, then re-run:  sudo pkg install $${PYVER}-sqlite3"; \
				exit 1; \
			}; \
		fi; \
		if ! command -v xmlsec1 >/dev/null 2>&1; then \
			echo "[INFO] Installing xmlsec1 (needed to build the xmlsec binding for python3-saml)..."; \
			sudo pkg install -y xmlsec1 || { \
				echo "[ERROR] Could not auto-install xmlsec1. Install it manually, then re-run:  sudo pkg install xmlsec1"; \
				exit 1; \
			}; \
		fi; \
		if ! command -v xgettext >/dev/null 2>&1; then \
			echo "[INFO] Installing gettext-tools (needed for i18n catalog extraction)..."; \
			sudo pkg install -y gettext-tools || { \
				echo "[ERROR] Could not auto-install gettext-tools. Install it manually, then re-run:  sudo pkg install gettext-tools"; \
				exit 1; \
			}; \
		fi; \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt; \
	else \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements-dev.txt; \
	fi
endif
	@echo "Installing requirements.txt (includes Selenium WebDriver)..."
ifeq ($(OS),Windows_NT)
	@$(WIN_ARM64_ENV) $(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements.txt
else
	@if [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[INFO] NetBSD - using /var/tmp and excluding Playwright and gevent..."; \
		export TMPDIR=/var/tmp && \
		export CC=/usr/pkg/gcc14/bin/gcc && \
		export CXX=/usr/pkg/gcc14/bin/g++ && \
		export CFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" && \
		export CXXFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" && \
		export LDFLAGS="-L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib -lstdc++" && \
		export LDSHARED="/usr/pkg/gcc14/bin/g++ -pthread -shared -L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib" && \
		export GRPC_PYTHON_BUILD_SYSTEM_OPENSSL=1 && \
		export GRPC_PYTHON_BUILD_SYSTEM_ZLIB=1 && \
		export GRPC_PYTHON_BUILD_SYSTEM_CARES=1 && \
		export GRPC_PYTHON_BUILD_EXT_COMPILER_JOBS=1 && \
		grep -v "playwright" requirements.txt | grep -v "gevent==" | $(PYTHON) -m pip install -c constraints-test.txt -r /dev/stdin || true; \
		echo "[INFO] Selenium will be used for browser testing on BSD systems"; \
	elif [ "$$(uname -s)" = "FreeBSD" ]; then \
		echo "[INFO] Installing packages except Playwright (not available on BSD systems)..."; \
		grep -v "playwright" requirements.txt | $(PYTHON) -m pip install -c constraints-test.txt -r /dev/stdin || true; \
		echo "[INFO] Selenium will be used for browser testing on BSD systems"; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "[INFO] OpenBSD - grpcio from the py3-grpcio package (8.0+) or a patched source build..."; \
		export TMPDIR=$$HOME/tmp && \
		$(MAKE) build-grpcio-openbsd || { echo "[ERROR] grpcio build failed - see ~/tmp/grpcio-build.log"; exit 1; }; \
		echo "[INFO] Now installing remaining dependencies..."; \
		export TMPDIR=$$HOME/tmp && \
		$(OPENBSD_CRYPTO_ENV) \
		grep -v "playwright" requirements.txt | $(PYTHON) -m pip install -c constraints-test.txt -r /dev/stdin || { echo "[ERROR] Failed to install requirements"; exit 1; }; \
		echo "[INFO] Selenium will be used for browser testing on BSD systems"; \
	else \
		$(PYTHON) -m pip install -c constraints-test.txt --upgrade --upgrade-strategy eager -r requirements.txt; \
	fi
endif
ifneq ($(OS),Windows_NT)
	@$(MAKE) --no-print-directory install-psycopg-c
endif
	@echo "Checking for BSD system C tracer requirements..."
	@$(PYTHON) scripts/check-bsd-deps.py
ifeq ($(OS),Windows_NT)
	@echo "[INFO] Windows detected - skipping BSD-specific package builds"
else
	@if [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[INFO] NetBSD detected - rebuilding Pillow with correct library paths..."; \
		export TMPDIR=/var/tmp && \
		export CFLAGS="-I/usr/pkg/include" && \
		export CXXFLAGS="-I/usr/pkg/include" && \
		export LDFLAGS="-L/usr/pkg/lib -Wl,-rpath,/usr/pkg/lib" && \
		$(PYTHON) -m pip cache remove Pillow 2>/dev/null || true; \
		$(PYTHON) -m pip uninstall -y Pillow && $(PYTHON) -m pip install --no-binary=:all: --no-cache-dir --force-reinstall Pillow==13.0.0; \
		echo "[OK] Pillow rebuilt for NetBSD"; \
		echo "[INFO] NetBSD detected - rebuilding grpcio with GCC 14 for C++ compatibility..."; \
		$(PYTHON) -m pip cache remove grpcio 2>/dev/null || true; \
		$(PYTHON) -m pip uninstall -y grpcio && \
		TMPDIR=/var/tmp \
		CC=/usr/pkg/gcc14/bin/gcc \
		CXX=/usr/pkg/gcc14/bin/g++ \
		CFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" \
		CXXFLAGS="-I/usr/pkg/include -fpermissive -Wno-error" \
		LDFLAGS="-L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib -lstdc++" \
		LDSHARED="/usr/pkg/gcc14/bin/g++ -pthread -shared -L/usr/pkg/gcc14/lib -Wl,-rpath,/usr/pkg/gcc14/lib" \
		GRPC_PYTHON_BUILD_SYSTEM_OPENSSL=1 \
		GRPC_PYTHON_BUILD_SYSTEM_ZLIB=1 \
		GRPC_PYTHON_BUILD_SYSTEM_CARES=1 \
		GRPC_PYTHON_BUILD_EXT_COMPILER_JOBS=1 \
		$(PYTHON) -m pip install --no-binary=:all: --no-cache-dir grpcio==1.86.1; \
		echo "[OK] grpcio rebuilt for NetBSD with GCC 14"; \
		echo "[INFO] Setting up pkgsrc + GCC 14 library paths in venv activate script..."; \
		if [ ! -f "$(VENV)/bin/activate.backup" ]; then \
			cp "$(VENV)/bin/activate" "$(VENV)/bin/activate.backup"; \
		fi; \
		grep -q "gcc14/lib:/usr/pkg/lib" "$(VENV)/bin/activate" || \
		echo 'export LD_LIBRARY_PATH="/usr/pkg/gcc14/lib:/usr/pkg/lib:$${LD_LIBRARY_PATH}"' >> "$(VENV)/bin/activate"; \
		echo "[OK] pkgsrc + GCC 14 library paths configured in venv"; \
		echo "[INFO] NetBSD detected - fixing websocket dependencies for Selenium compatibility..."; \
		$(PYTHON) -m pip uninstall -y websocket 2>/dev/null || true; \
		rm -rf $(VENV_DIR)/lib/python*/site-packages/websocket $(VENV_DIR)/lib/python*/site-packages/websocket-*.dist-info 2>/dev/null || true; \
		$(PYTHON) -m pip install --force-reinstall websocket-client==1.9.2 websockets==17.4; \
		echo "[OK] websocket dependencies fixed for NetBSD Selenium support"; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "[INFO] OpenBSD detected - fixing websocket dependencies for Selenium compatibility..."; \
		$(PYTHON) -m pip uninstall -y websocket 2>/dev/null || true; \
		rm -rf $(VENV_DIR)/lib/python*/site-packages/websocket $(VENV_DIR)/lib/python*/site-packages/websocket-*.dist-info 2>/dev/null || true; \
		export TMPDIR=$$HOME/tmp && $(PYTHON) -m pip install --force-reinstall websocket-client==1.9.2 websockets==17.4; \
		echo "[OK] websocket dependencies fixed for OpenBSD Selenium support"; \
	fi
endif
	@echo "Installing OpenBAO for secrets management..."
ifdef OPENBAO_BIN
	@echo "[OK] OPENBAO_BIN is set to $(OPENBAO_BIN), skipping install-openbao.py"
else
	@$(PYTHON) scripts/install-openbao.py
endif
ifeq ($(OS),Windows_NT)
	@echo "Installing telemetry stack (OpenTelemetry + Prometheus)..."
	@$(PYTHON) scripts/install-telemetry.py || echo "[WARNING] Telemetry installation failed - continuing without telemetry"
else
	@if [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[INFO] NetBSD detected - building Prometheus from source..."; \
		if [ -f "$$HOME/.local/bin/prometheus" ]; then \
			echo "[OK] Prometheus already installed"; \
		elif ! command -v go >/dev/null 2>&1; then \
			echo "[WARN] Go not found - skipping Prometheus build (optional telemetry component)."; \
			echo "       Install Go with:  pkgin install go   then re-run:  gmake install-dev"; \
		else \
			( mkdir -p /tmp/prometheus-build && \
			cd /tmp/prometheus-build && \
			rm -rf prometheus && \
			git clone --depth 1 --branch v3.1.0 https://github.com/prometheus/prometheus.git && \
			cd prometheus && \
			echo "[INFO] Building Prometheus (this may take several minutes)..." && \
			go build ./cmd/prometheus && \
			go build ./cmd/promtool && \
			mkdir -p $$HOME/.local/bin && \
			cp prometheus promtool $$HOME/.local/bin/ && \
			chmod +x $$HOME/.local/bin/prometheus $$HOME/.local/bin/promtool && \
			cd /tmp && rm -rf /tmp/prometheus-build && \
			echo "[OK] Prometheus built and installed to ~/.local/bin" ) || \
			echo "[WARNING] Prometheus build failed - continuing without it (optional telemetry component)"; \
		fi; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "[INFO] OpenBSD detected - building Prometheus from source..."; \
		if [ -f "$$HOME/.local/bin/prometheus" ]; then \
			echo "[OK] Prometheus already installed"; \
		elif ! command -v go >/dev/null 2>&1; then \
			echo "[WARN] Go not found - skipping Prometheus build (optional telemetry component)."; \
			echo "       Install Go with:  pkg_add go   then re-run:  gmake install-dev"; \
		else \
			( mkdir -p $$HOME/tmp/prometheus-build && \
			export GOCACHE=$$HOME/tmp/go-cache && \
			export GOMODCACHE=$$HOME/tmp/go-mod-cache && \
			export GOTMPDIR=$$HOME/tmp/go-tmp && \
			mkdir -p $$HOME/tmp/go-cache $$HOME/tmp/go-mod-cache $$HOME/tmp/go-tmp && \
			cd $$HOME/tmp/prometheus-build && \
			rm -rf prometheus && \
			git clone --depth 1 --branch v3.1.0 https://github.com/prometheus/prometheus.git && \
			cd prometheus && \
			echo "[INFO] Building Prometheus (this may take several minutes)..." && \
			go build ./cmd/prometheus && \
			go build ./cmd/promtool && \
			mkdir -p $$HOME/.local/bin && \
			cp prometheus promtool $$HOME/.local/bin/ && \
			chmod +x $$HOME/.local/bin/prometheus $$HOME/.local/bin/promtool && \
			cd $$HOME && rm -rf $$HOME/tmp/prometheus-build && \
			echo "[OK] Prometheus built and installed to ~/.local/bin" ) || \
			echo "[WARNING] Prometheus build failed - continuing without it (optional telemetry component)"; \
		fi; \
	fi
	@echo "Installing telemetry stack (OpenTelemetry + Prometheus)..."
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		doas $(PYTHON) scripts/install-telemetry.py || echo "[WARNING] Telemetry installation failed - continuing without telemetry"; \
	else \
		sudo -H $(PYTHON) scripts/install-telemetry.py || echo "[WARNING] Telemetry installation failed - continuing without telemetry"; \
	fi
endif
	@echo "Setting up WebDriver for screenshots..."
	@$(PYTHON) scripts/install-browsers.py || echo "[WARN] WebDriver/browser setup failed - continuing (screenshot/UI tests may not work; install a browser, e.g. 'doas pkgin install chromium' on NetBSD)"
ifeq ($(OS),Windows_NT)
	@echo "Installing Playwright browsers for Windows..."
	@$(PYTHON) -m playwright install chromium firefox webkit 2>nul || echo "Playwright browser installation failed - continuing with Selenium fallback"
else
	@if [ "$$(uname -s)" != "OpenBSD" ] && [ "$$(uname -s)" != "FreeBSD" ] && [ "$$(uname -s)" != "NetBSD" ]; then \
		echo "Installing Playwright browsers for Unix-like system..."; \
		$(PYTHON) -m playwright install chromium firefox webkit 2>/dev/null || echo "Playwright browser installation failed - continuing with Selenium fallback"; \
		echo "Checking Playwright browser dependencies..."; \
		$(PYTHON) -c "from playwright.sync_api import sync_playwright; exec('with sync_playwright() as p: browser = p.chromium.launch(headless=True); browser.close(); print(\"✓ Playwright dependencies working\")')" 2>/dev/null || ( \
			echo "Installing Playwright system dependencies..."; \
			echo "This may prompt for sudo password to install system packages..."; \
			if command -v sudo >/dev/null 2>&1; then \
				sudo -H $(PYTHON) -m playwright install-deps 2>/dev/null || ( \
					echo ""; \
					echo "❌ Playwright automatic dependency installation failed."; \
					echo "   Installing manually..."; \
					echo ""; \
					sudo -H apt-get update -qq && \
					sudo -H apt-get install -y \
						libicu76 libavif16 libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 \
						libatspi2.0-0t64 libcairo2 libcups2t64 libdbus-1-3 libdrm2 libgbm1 \
						libglib2.0-0t64 libnspr4 libnss3 libpango-1.0-0 libx11-6 libxcb1 \
						libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 libxrandr2 \
						libcairo-gobject2 libfontconfig1 libfreetype6 libgdk-pixbuf-2.0-0 \
						libgtk-3-0t64 libpangocairo-1.0-0 libx11-xcb1 libxcb-shm0 libxcursor1 \
						libxi6 libxrender1 fonts-liberation xvfb && \
					echo "✓ Comprehensive dependency installation completed" \
				); \
			else \
				echo "❌ sudo not available and Playwright dependencies needed manual installation"; \
			fi \
		); \
	else \
		echo "BSD system detected - skipping Playwright browser installation (using Selenium)"; \
	fi
endif
	@echo "Installing TypeScript/React development dependencies..."
ifeq ($(OS),Windows_NT)
	@cd frontend && npm install --include=optional
else
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		mkdir -p $$HOME/.npm-cache && \
		cd frontend && npm install --include=optional --cache=$$HOME/.npm-cache; \
	else \
		cd frontend && npm install --include=optional; \
	fi
endif
	@echo "Ensuring esbuild optional dependencies are installed..."
ifeq ($(OS),Windows_NT)
	@REM npm 11 rejects directly installing a package that is also pinned in
	@REM package.json "overrides" (esbuild) → EOVERRIDE. The overrides pin plus
	@REM --include=optional already fetch the correct per-platform esbuild binary
	@REM (incl. @esbuild/win32-arm64), so just ensure optional deps here.
	@cd frontend && npm install --include=optional
else
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		cd frontend && npm uninstall esbuild && npm install esbuild@^0.28.1 --cache=$$HOME/.npm-cache; \
	else \
		cd frontend && npm uninstall esbuild && npm install esbuild@^0.28.1; \
	fi
endif
	@echo "Installing packaging/installer build tools for your platform..."
ifeq ($(OS),Windows_NT)
	@echo "[INFO] Windows detected - checking for WiX Toolset..."
	@where wix >nul 2>&1 && echo "✓ WiX Toolset already installed" || ( \
		echo "[WARNING] WiX Toolset not found. Please install manually:" && \
		echo "  Download from: https://wixtoolset.org/releases/" && \
		echo "  Or via winget: winget install --id=WiXToolset.WiX -e" \
	)
else
	@if [ -f /etc/redhat-release ]; then \
		echo "[INFO] Red Hat-based system detected - checking for RPM build tools..."; \
		MISSING_PKGS=""; \
		command -v rpmbuild >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpm-build"; \
		command -v rpmdev-setuptree >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpmdevtools"; \
		rpm -q python3-devel >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python3-devel"; \
		rpm -q python3-setuptools >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python3-setuptools"; \
		rpm -q nodejs >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS nodejs"; \
		if [ -n "$$MISSING_PKGS" ]; then \
			echo "Missing packages:$$MISSING_PKGS"; \
			echo "Installing RPM build tools..."; \
			if command -v dnf >/dev/null 2>&1; then \
				echo "Running: sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync"; \
				sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync || \
				echo "[WARNING] Could not install RPM build tools. Run manually: sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync"; \
			else \
				echo "Running: sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync"; \
				sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync || \
				echo "[WARNING] Could not install RPM build tools. Run manually: sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools nodejs rsync"; \
			fi; \
		else \
			echo "✓ All RPM build tools already installed"; \
		fi; \
		echo "[INFO] Checking for Flatpak build tools..."; \
		MISSING_FLATPAK=""; \
		if ! command -v flatpak >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak"; \
		fi; \
		if ! command -v flatpak-builder >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak-builder"; \
		fi; \
		if [ -n "$$MISSING_FLATPAK" ]; then \
			echo "Missing Flatpak tools:$$MISSING_FLATPAK"; \
			echo "Installing Flatpak build tools..."; \
			if command -v dnf >/dev/null 2>&1; then \
				echo "Running: sudo dnf install -y flatpak flatpak-builder"; \
				sudo dnf install -y flatpak flatpak-builder || { \
					echo "[WARNING] Could not install Flatpak tools. Run manually: sudo dnf install -y flatpak flatpak-builder"; \
				}; \
			else \
				echo "Running: sudo yum install -y flatpak flatpak-builder"; \
				sudo yum install -y flatpak flatpak-builder || { \
					echo "[WARNING] Could not install Flatpak tools. Run manually: sudo yum install -y flatpak flatpak-builder"; \
				}; \
			fi; \
		else \
			echo "✓ Flatpak build tools already installed"; \
		fi; \
		if command -v flatpak >/dev/null 2>&1; then \
			if ! flatpak remote-list --user | grep -q flathub; then \
				echo "Adding Flathub repository (user)..."; \
				flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo || { \
					echo "[WARNING] Could not add Flathub repository"; \
				}; \
			else \
				echo "✓ Flathub repository already configured (user)"; \
			fi; \
		fi; \
		echo "[INFO] Checking for bare-metal provisioning tooling (Phase 18.2 - PXE/iPXE + bootdisk ISOs)..."; \
		MISSING_PXE=""; \
		[ -f /usr/share/syslinux/pxelinux.0 ] || MISSING_PXE="$$MISSING_PXE syslinux-tftpboot"; \
		[ -f /usr/share/syslinux/isolinux.bin ] || MISSING_PXE="$$MISSING_PXE syslinux"; \
		[ -f /usr/share/ipxe/ipxe.lkrn ] || MISSING_PXE="$$MISSING_PXE ipxe-bootimgs"; \
		command -v xorriso >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE xorriso"; \
		command -v qemu-img >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE qemu-img"; \
		if [ -n "$$MISSING_PXE" ]; then \
			echo "Missing bare-metal provisioning tools:$$MISSING_PXE"; \
			echo "Only needed on a dev box that runs the provisioning tests"; \
			echo "or the Phase 18.2 VM harness."; \
			if command -v dnf >/dev/null 2>&1; then \
				echo "Running: sudo dnf install -y$$MISSING_PXE"; \
				sudo dnf install -y $$MISSING_PXE || \
				echo "[WARNING] Could not install provisioning tools. Run manually: sudo dnf install -y$$MISSING_PXE"; \
			else \
				echo "Running: sudo yum install -y$$MISSING_PXE"; \
				sudo yum install -y $$MISSING_PXE || \
				echo "[WARNING] Could not install provisioning tools. Run manually: sudo yum install -y$$MISSING_PXE"; \
			fi; \
		else \
			echo "✓ All bare-metal provisioning tools already installed"; \
		fi; \
	elif [ -f /etc/os-release ] && grep -qE "^ID=\"?(opensuse-leap|opensuse-tumbleweed|sles)\"?" /etc/os-release; then \
		echo "[INFO] openSUSE/SLES detected - checking for RPM build tools..."; \
		MISSING_PKGS=""; \
		command -v rpmbuild >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpm-build"; \
		command -v rpmdev-setuptree >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpmdevtools"; \
		rpm -q python311-devel >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python311-devel"; \
		rpm -q python3-setuptools >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python3-setuptools"; \
		rpm -q nodejs >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS nodejs"; \
		if [ -n "$$MISSING_PKGS" ]; then \
			echo "Missing packages:$$MISSING_PKGS"; \
			echo "Installing RPM build tools..."; \
			echo "Running: sudo zypper install -y rpm-build rpmdevtools python311-devel python3-setuptools nodejs rsync"; \
			sudo zypper install -y rpm-build rpmdevtools python311-devel python3-setuptools nodejs rsync || \
			echo "[WARNING] Could not install RPM build tools. Run manually: sudo zypper install -y rpm-build rpmdevtools python311-devel python3-setuptools nodejs rsync"; \
		else \
			echo "✓ All RPM build tools already installed"; \
		fi; \
		echo "[INFO] Checking for Flatpak build tools..."; \
		MISSING_FLATPAK=""; \
		if ! command -v flatpak >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak"; \
		fi; \
		if ! command -v flatpak-builder >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak-builder"; \
		fi; \
		if [ -n "$$MISSING_FLATPAK" ]; then \
			echo "Missing Flatpak tools:$$MISSING_FLATPAK"; \
			echo "Installing Flatpak build tools..."; \
			echo "Running: sudo zypper install -y flatpak flatpak-builder"; \
			sudo zypper install -y flatpak flatpak-builder || { \
				echo "[WARNING] Could not install Flatpak tools. Run manually: sudo zypper install -y flatpak flatpak-builder"; \
			}; \
		else \
			echo "✓ Flatpak build tools already installed"; \
		fi; \
		if command -v flatpak >/dev/null 2>&1; then \
			if ! flatpak remote-list --user | grep -q flathub; then \
				echo "Adding Flathub repository (user)..."; \
				flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo || { \
					echo "[WARNING] Could not add Flathub repository"; \
				}; \
			else \
				echo "✓ Flathub repository already configured (user)"; \
			fi; \
		fi; \
		echo "[INFO] Checking for bare-metal provisioning tooling (Phase 18.2 - PXE/iPXE + bootdisk ISOs)..."; \
		MISSING_PXE=""; \
		[ -f /usr/share/syslinux/pxelinux.0 ] || MISSING_PXE="$$MISSING_PXE syslinux"; \
		[ -f /usr/share/ipxe/ipxe.lkrn ] || MISSING_PXE="$$MISSING_PXE ipxe-bootimgs"; \
		command -v xorriso >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE xorriso"; \
		command -v qemu-img >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE qemu-tools"; \
		if [ -n "$$MISSING_PXE" ]; then \
			echo "Missing bare-metal provisioning tools:$$MISSING_PXE"; \
			echo "Only needed on a dev box that runs the provisioning tests"; \
			echo "or the Phase 18.2 VM harness."; \
			echo "Running: sudo zypper install -y$$MISSING_PXE"; \
			sudo zypper install -y $$MISSING_PXE || \
			echo "[WARNING] Could not install provisioning tools. Run manually: sudo zypper install -y$$MISSING_PXE"; \
		else \
			echo "✓ All bare-metal provisioning tools already installed"; \
		fi; \
	elif [ "$$(uname -s)" = "Linux" ] && [ -f /etc/lsb-release ] && grep -q Ubuntu /etc/lsb-release 2>/dev/null; then \
		echo "[INFO] Ubuntu/Debian detected - checking for packaging build tools..."; \
		MISSING_PKGS=""; \
		command -v dpkg-buildpackage >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS devscripts"; \
		dpkg -l dh-python 2>/dev/null | grep -q "^ii" || MISSING_PKGS="$$MISSING_PKGS dh-python"; \
		dpkg -l python3-all 2>/dev/null | grep -q "^ii" || MISSING_PKGS="$$MISSING_PKGS python3-all"; \
		dpkg -l debhelper 2>/dev/null | grep -q "^ii" || MISSING_PKGS="$$MISSING_PKGS debhelper"; \
		dpkg -l lintian 2>/dev/null | grep -q "^ii" || MISSING_PKGS="$$MISSING_PKGS lintian"; \
		if [ -n "$$MISSING_PKGS" ]; then \
			echo "Missing packages:$$MISSING_PKGS"; \
			echo "Installing Debian packaging build tools..."; \
			echo "Running: sudo apt-get install -y debhelper dh-python python3-all python3-setuptools build-essential devscripts lintian nodejs npm"; \
			sudo apt-get update && sudo apt-get install -y debhelper dh-python python3-all python3-setuptools build-essential devscripts lintian nodejs npm || \
			echo "[WARNING] Could not install packaging tools. Run manually: sudo apt-get install -y debhelper dh-python python3-all python3-setuptools build-essential devscripts lintian nodejs npm"; \
		else \
			echo "✓ All packaging build tools already installed"; \
		fi; \
		echo "[INFO] Checking for KVM host tooling (only used when running an agent on this host that manages KVM child hosts)..."; \
		MISSING_KVM=""; \
		(command -v genisoimage >/dev/null 2>&1 || command -v mkisofs >/dev/null 2>&1 || command -v xorrisofs >/dev/null 2>&1) || MISSING_KVM="$$MISSING_KVM genisoimage"; \
		command -v qemu-img >/dev/null 2>&1 || MISSING_KVM="$$MISSING_KVM qemu-utils"; \
		command -v virt-install >/dev/null 2>&1 || MISSING_KVM="$$MISSING_KVM virtinst"; \
		command -v virsh >/dev/null 2>&1 || MISSING_KVM="$$MISSING_KVM libvirt-clients"; \
		if [ -n "$$MISSING_KVM" ]; then \
			echo "Missing KVM host tools:$$MISSING_KVM"; \
			echo "These are required on agent hosts that the server dispatches"; \
			echo "Pro+ virtualization_engine create plans to.  Single-box"; \
			echo "dev setups need them locally; pure-server hosts don't."; \
			echo "Running: sudo apt-get install -y$$MISSING_KVM"; \
			sudo apt-get install -y $$MISSING_KVM || \
			echo "[WARNING] Could not install KVM host tools. Run manually: sudo apt-get install -y$$MISSING_KVM"; \
		else \
			echo "✓ All KVM host tools already installed"; \
		fi; \
		echo "[INFO] Checking for bare-metal provisioning tooling (Phase 18.2 - PXE/iPXE + bootdisk ISOs)..."; \
		MISSING_PXE=""; \
		[ -f /usr/lib/PXELINUX/pxelinux.0 ] || [ -f /usr/lib/syslinux/pxelinux.0 ] || MISSING_PXE="$$MISSING_PXE pxelinux"; \
		[ -f /usr/lib/syslinux/modules/bios/ldlinux.c32 ] || MISSING_PXE="$$MISSING_PXE syslinux-common"; \
		[ -f /usr/lib/ipxe/ipxe.lkrn ] || MISSING_PXE="$$MISSING_PXE ipxe"; \
		[ -f /usr/lib/ISOLINUX/isolinux.bin ] || MISSING_PXE="$$MISSING_PXE isolinux"; \
		command -v xorriso >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE xorriso"; \
		command -v qemu-img >/dev/null 2>&1 || MISSING_PXE="$$MISSING_PXE qemu-utils"; \
		if [ -n "$$MISSING_PXE" ]; then \
			echo "Missing bare-metal provisioning tools:$$MISSING_PXE"; \
			echo "pxelinux/syslinux + ipxe provide the netboot loaders the"; \
			echo "provisioning server hands out; isolinux + xorriso build the"; \
			echo "bootdisk ISOs for networks without PXE; qemu-utils backs the"; \
			echo "VM harness.  Only needed on a dev box that runs the"; \
			echo "provisioning tests or the 18.2 VM harness."; \
			echo "Running: sudo apt-get install -y$$MISSING_PXE"; \
			sudo apt-get install -y $$MISSING_PXE || \
			echo "[WARNING] Could not install provisioning tools. Run manually: sudo apt-get install -y$$MISSING_PXE"; \
		else \
			echo "✓ All bare-metal provisioning tools already installed"; \
		fi; \
		echo "[INFO] Checking for Snap build tools..."; \
		if ! command -v snap >/dev/null 2>&1; then \
			echo "snapd not found - installing..."; \
			echo "Running: sudo apt-get install -y snapd"; \
			sudo apt-get install -y snapd || { \
				echo "[WARNING] Could not install snapd. Run manually: sudo apt-get install -y snapd"; \
			}; \
			echo "Ensuring snapd service is enabled and started..."; \
			sudo systemctl enable --now snapd.socket || true; \
			sudo systemctl start snapd || true; \
			echo "Waiting for snapd to initialize..."; \
			sleep 5; \
		fi; \
		if ! snap list 2>/dev/null | grep -q snapcraft; then \
			echo "snapcraft not found - installing..."; \
			echo "Running: sudo snap install snapcraft --classic"; \
			sudo snap install snapcraft --classic || { \
				echo "[WARNING] Could not install snapcraft. Run manually: sudo snap install snapcraft --classic"; \
			}; \
		else \
			echo "✓ snapcraft already installed"; \
		fi; \
		echo "[INFO] Checking for LXD..."; \
		if ! snap list 2>/dev/null | grep -q lxd; then \
			echo "LXD not found - installing..."; \
			echo "Running: sudo snap install lxd"; \
			sudo snap install lxd || { \
				echo "[WARNING] Could not install LXD. Run manually: sudo snap install lxd"; \
			}; \
		else \
			echo "✓ LXD already installed"; \
		fi; \
		echo "[INFO] Configuring LXD..."; \
		sudo lxd init --auto 2>/dev/null || true; \
		echo "[INFO] Adding /dev/random, /dev/urandom, and /dev/zero to LXD profiles..."; \
		lxc profile device show default | grep -q "random:" || { \
			lxc profile device add default random unix-char path=/dev/random source=/dev/random || \
			echo "[WARNING] Could not add /dev/random to LXD profile. Run manually: lxc profile device add default random unix-char path=/dev/random source=/dev/random"; \
		}; \
		lxc profile device show default | grep -q "urandom:" || { \
			lxc profile device add default urandom unix-char path=/dev/urandom source=/dev/urandom || \
			echo "[WARNING] Could not add /dev/urandom to LXD profile. Run manually: lxc profile device add default urandom unix-char path=/dev/urandom source=/dev/urandom"; \
		}; \
		lxc profile device show default | grep -q "zero:" || { \
			lxc profile device add default zero unix-char path=/dev/zero source=/dev/zero || \
			echo "[WARNING] Could not add /dev/zero to LXD profile. Run manually: lxc profile device add default zero unix-char path=/dev/zero source=/dev/zero"; \
		}; \
		echo "✓ LXD configured for snapcraft"; \
		if ! groups | grep -q lxd; then \
			echo ""; \
			echo "=============================================="; \
			echo "IMPORTANT: Adding your user to the lxd group"; \
			echo "=============================================="; \
			sudo usermod -aG lxd $$USER || { \
				echo "[WARNING] Could not add user to lxd group. Run manually: sudo usermod -aG lxd $$USER"; \
			}; \
			echo ""; \
			echo "✓ You have been added to the lxd group"; \
			echo ""; \
			echo "IMPORTANT: You MUST log out and log back in for this to take effect!"; \
			echo "          After logging back in, you can run 'make snap' to build snaps."; \
			echo ""; \
		else \
			echo "✓ User already in lxd group"; \
		fi; \
		echo "[INFO] Checking for Flatpak build tools..."; \
		MISSING_FLATPAK=""; \
		if ! command -v flatpak >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak"; \
		fi; \
		if ! command -v flatpak-builder >/dev/null 2>&1; then \
			MISSING_FLATPAK="$$MISSING_FLATPAK flatpak-builder"; \
		fi; \
		if [ -n "$$MISSING_FLATPAK" ]; then \
			echo "Missing Flatpak tools:$$MISSING_FLATPAK"; \
			echo "Installing Flatpak build tools..."; \
			echo "Running: sudo apt-get install -y flatpak flatpak-builder"; \
			sudo apt-get install -y flatpak flatpak-builder || { \
				echo "[WARNING] Could not install Flatpak tools. Run manually: sudo apt-get install -y flatpak flatpak-builder"; \
			}; \
		else \
			echo "✓ Flatpak build tools already installed"; \
		fi; \
		if command -v flatpak >/dev/null 2>&1; then \
			if ! flatpak remote-list --user | grep -q flathub; then \
				echo "Adding Flathub repository (user)..."; \
				flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo || { \
					echo "[WARNING] Could not add Flathub repository"; \
				}; \
			else \
				echo "✓ Flathub repository already configured (user)"; \
			fi; \
		fi; \
	elif [ "$$(uname -s)" = "FreeBSD" ]; then \
		echo "[INFO] FreeBSD detected - checking for packaging tools..."; \
		if ! command -v pkgconf >/dev/null 2>&1; then \
			echo "pkgconf not found - installing..."; \
			echo "Running: sudo pkg install -y pkgconf"; \
			sudo pkg install -y pkgconf || { \
				echo "[WARNING] Could not install pkgconf. Run manually: sudo pkg install -y pkgconf"; \
			}; \
		else \
			echo "✓ pkgconf already installed"; \
		fi; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "[INFO] OpenBSD detected - package building uses standard ports system"; \
		echo "      No additional tools needed beyond base system"; \
	elif [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[INFO] NetBSD detected - package building uses pkg_create (in base)"; \
		echo "      No additional tools needed beyond base system"; \
	elif [ -f /etc/redhat-release ]; then \
		echo "[INFO] Red Hat-based system detected - checking for RPM build tools..."; \
		MISSING_PKGS=""; \
		command -v rpmbuild >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpm-build"; \
		command -v rpmdev-setuptree >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS rpmdevtools"; \
		rpm -q python3-devel >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python3-devel"; \
		rpm -q python3-setuptools >/dev/null 2>&1 || MISSING_PKGS="$$MISSING_PKGS python3-setuptools"; \
		if [ -n "$$MISSING_PKGS" ]; then \
			echo "Missing packages:$$MISSING_PKGS"; \
			echo "Installing RPM build tools..."; \
			if command -v dnf >/dev/null 2>&1; then \
				echo "Running: sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync"; \
				sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync || \
				echo "[WARNING] Could not install RPM build tools. Run manually: sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync"; \
			else \
				echo "Running: sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync"; \
				sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync || \
				echo "[WARNING] Could not install RPM build tools. Run manually: sudo yum install -y rpm-build rpmdevtools python3-devel python3-setuptools rsync"; \
			fi; \
		else \
			echo "✓ RPM build tools already installed"; \
		fi; \
	fi
endif
	@echo "Installing ESLint security plugins..."
ifeq ($(OS),Windows_NT)
	@cd frontend && npm install eslint-plugin-security eslint-plugin-no-unsanitized
else
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		cd frontend && npm install eslint-plugin-security eslint-plugin-no-unsanitized --cache=$$HOME/.npm-cache; \
	else \
		cd frontend && npm install eslint-plugin-security eslint-plugin-no-unsanitized; \
	fi
endif
	@echo "Setting up MSW (Mock Service Worker) for API mocking..."
ifeq ($(OS),Windows_NT)
	@cd frontend && npm install --save-dev msw
else
	@if [ "$$(uname -s)" = "OpenBSD" ]; then \
		cd frontend && npm install --save-dev msw --cache=$$HOME/.npm-cache; \
	else \
		cd frontend && npm install --save-dev msw; \
	fi
endif
	@echo "Initializing MSW browser setup (for optional development use)..."
	@cd frontend && npx msw init public/ --save
	@echo "Running database migrations to ensure tables exist (registry + shared + tenant chains)..."
	@$(PYTHON) -m alembic --name registry upgrade head || echo "Registry migration failed - you may need to configure the database first"
	@$(PYTHON) -m alembic --name shared upgrade head || echo "Shared migration failed - you may need to configure the database first"
	@$(PYTHON) -m alembic upgrade head || echo "Tenant migration failed - you may need to configure the database first"
ifeq ($(OS),Windows_NT)
	@echo "Checking for grep installation on Windows..."
	@where grep >nul 2>nul || echo "Note: grep not found. You may want to install it via chocolatey: choco install grep"
endif
ifeq ($(OS),Windows_NT)
	@where eslint >nul 2>nul || (echo "Installing global ESLint..." && npm install -g eslint @typescript-eslint/parser @typescript-eslint/eslint-plugin)
else
	@if ! command -v eslint >/dev/null 2>&1; then \
		echo "Installing global ESLint..."; \
		npm install -g eslint @typescript-eslint/parser @typescript-eslint/eslint-plugin; \
	fi
endif
ifeq ($(OS),Windows_NT)
	@echo "[INFO] Artillery (performance testing) is fetched on demand via npx during 'make test-performance' (no global install needed)"
else
	@if [ "$$(uname -s)" = "OpenBSD" ] || [ "$$(uname -s)" = "FreeBSD" ] || [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "[SKIP] Artillery not supported on $$(uname -s) - performance tests will be skipped"; \
	else \
		echo "[INFO] Artillery (performance testing) is fetched on demand via npx during 'make test-performance' (no global install needed)"; \
	fi
endif
	@echo "[OK] Development dependencies installation completed"
	@echo ""
	@echo "=== Optional: SonarQube/SonarCloud Setup ==="
	@echo "For code quality scanning with 'make sonarqube-scan', choose one option:"
	@echo ""
	@echo "  1. SonarCloud (recommended for CI/CD):"
	@echo "     - Sign up at https://sonarcloud.io and import this project"
	@echo "     - Generate a token and add to your environment:"
	@echo "       export SONAR_TOKEN=your_token_here"
	@echo ""
	@echo "  2. Local SonarQube (Docker auto-start):"
	@echo "     - Just run 'make sonarqube-scan' with Docker installed"
	@echo "     - A temporary SonarQube container will start automatically"
	@echo ""
	@echo "  3. Install scanner locally: make install-sonar-scanner"
	@echo ""
	@echo "Development environment setup complete!"

# Database migration target.
#
# Depends on ``stop`` so the running backend releases its sessions on
# the ``host`` table (and any other tables alembic might ALTER) before
# we run DDL.  Without this, PostgreSQL's ``ALTER TABLE ... ADD COLUMN``
# queues behind the backend's idle-in-transaction sessions and the
# whole thing hangs indefinitely.  The ``stop`` target is a no-op when
# nothing is running, so this is safe on fresh installs / CI.
#
# After migrate completes the user has to start the server back up
# themselves (``make start``) -- we don't auto-start because if migrate
# failed they'd want to investigate before restarting.
migrate: stop
	@echo "Running database migrations (via sysmanage-migrate -- the same tool"
	@echo "operators run in production)..."
ifeq ($(OS),Windows_NT)
	@REM Windows dev runs single-tenant/homelab in practice: run the migrator
	@REM directly. If multi-tenancy is enabled, start OpenBAO first with
	@REM 'make start-openbao' (the per-tenant fan-out needs it to lease creds).
	@$(PYTHON) scripts/sysmanage_migrate.py
else
	@# Multi-tenancy: 'make stop' took OpenBAO down, but the per-tenant fan-out
	@# inside sysmanage-migrate needs it up to lease credentials -- so start it
	@# just for the migration and stop it again, restoring the clean stopped
	@# state. Single-tenant: no OpenBAO needed, run the tool directly.
	@if $(PYTHON) -c "from backend.config import config; import sys; sys.exit(0 if config.is_multitenancy_enabled() else 1)" 2>/dev/null; then \
		echo "multi-tenancy is ON -- starting OpenBAO for the per-tenant fan-out..."; \
		./scripts/start-openbao.sh >/dev/null 2>&1 || true; \
		$(PYTHON) scripts/sysmanage_migrate.py; \
		rc=$$?; \
		echo "stopping OpenBAO (restoring the stopped state)..."; \
		./scripts/stop-openbao.sh >/dev/null 2>&1 || true; \
		if [ $$rc -ne 0 ]; then exit $$rc; fi; \
	else \
		$(PYTHON) scripts/sysmanage_migrate.py; \
	fi
endif
	@echo ""
	@echo "NOTE: In the default single-database deployment all chains run against"
	@echo "      the SAME database (collapsed/homelab mode)."
	@echo "      backend / frontend / telemetry / OpenBAO were stopped before migrate."
	@echo "      Run 'make start' to bring everything back up."

# Fan out the tenant chain to every provisioned tenant database (standalone).
# 'make migrate' already does this; use this target to re-run JUST the fan-out
# (e.g. after adding a tenant) while the stack is up -- OpenBAO must be running.
migrate-tenants: $(VENV_ACTIVATE)
	@echo "=== Migrating per-tenant databases (requires OpenBAO running) ==="
	@$(PYTHON) scripts/sysmanage_migrate.py --tenants-only

# ---------------------------------------------------------------------------
# i18n translation backfill via the GPU translation service (scripts/translation-
# service).  IDEMPOTENT: only untranslated strings are sent, so re-run any time
# to pick up new English.  Point it at your running service with either:
#     export TRANSLATION_SERVICE_URL=http://beast:8765
#   or:  make translate SERVICE=http://beast:8765
#
# SCOPE: ``make translate`` here does THIS repo's own stores only -- frontend
# (JSON) + backend (gettext).  Every other repo's ``make translate`` does its
# own locales; nothing reaches across repository boundaries.
# ---------------------------------------------------------------------------
SERVICE ?= $(or $(TRANSLATION_SERVICE_URL),http://localhost:8765)
TRANSLATE_PROJECTS ?= frontend backend
TRANSLATE := scripts/translation-service/i18n_backfill.py

translate: $(VENV_ACTIVATE)
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -c "import polib" >nul 2>&1 || $(PIP) install --quiet polib
	@$(foreach p,$(TRANSLATE_PROJECTS),$(PYTHON) $(TRANSLATE) --project $(p) --service "$(SERVICE)" --fail-on-gaps && )echo [OK] translation backfill complete (frontend + backend).
else
	@$(PYTHON) -c "import polib" 2>/dev/null || $(PIP) install --quiet polib
	@rc=0; for p in $(TRANSLATE_PROJECTS); do \
		echo ""; echo "=== make translate: $$p  (service $(SERVICE)) ==="; \
		$(PYTHON) $(TRANSLATE) --project $$p --service "$(SERVICE)" --fail-on-gaps || rc=$$?; \
	done; \
	if [ $$rc -ne 0 ]; then \
		echo ""; \
		echo "########################################################################"; \
		echo "# make translate FAILED -- one or more projects have untranslated locales"; \
		echo "# (see the per-project banners above).  Locales must be 100%.";  \
		echo "########################################################################"; \
		exit $$rc; \
	fi; \
	echo ""; echo "[OK] translation backfill complete -- frontend + backend at 100%."
endif
	@$(MAKE) --no-print-directory i18n-verify-run SERVICE="$(SERVICE)"

translate-dry: $(VENV_ACTIVATE)
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -c "import polib" >nul 2>&1 || $(PIP) install --quiet polib
	@$(foreach p,$(TRANSLATE_PROJECTS),$(PYTHON) $(TRANSLATE) --project $(p) --dry-run && )echo [OK] dry-run complete.
else
	@$(PYTHON) -c "import polib" 2>/dev/null || $(PIP) install --quiet polib
	@for p in $(TRANSLATE_PROJECTS); do \
		echo ""; echo "=== translate (dry-run): $$p ==="; \
		$(PYTHON) $(TRANSLATE) --project $$p --dry-run || exit $$?; \
	done
endif

# Offline translation-completeness GATE -- no service, no writes, no network.
# Scans THIS repo's own locale stores (frontend JSON + backend gettext) and
# fails loudly (non-zero) if any string is still untranslated.  Safe for CI /
# release hooks; see the i18n-gate job in build-and-release.yml.  Sibling repos
# (docs / proplus / agent) gate themselves via their own `make translate-check`.
TRANSLATE_CHECK_PROJECTS ?= frontend backend
translate-check: $(VENV_ACTIVATE)
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -c "import polib" >nul 2>&1 || $(PIP) install --quiet polib
	@$(foreach p,$(TRANSLATE_CHECK_PROJECTS),$(PYTHON) $(TRANSLATE) --project $(p) --check && )echo [OK] all locales complete.
else
	@$(PYTHON) -c "import polib" 2>/dev/null || $(PIP) install --quiet polib
	@rc=0; for p in $(TRANSLATE_CHECK_PROJECTS); do \
		echo ""; echo "=== translate-check (offline): $$p ==="; \
		$(PYTHON) $(TRANSLATE) --project $$p --check || rc=$$?; \
	done; \
	[ $$rc -eq 0 ] || exit $$rc
endif

provision-bootstrap: $(VENV_ACTIVATE)
	@echo "=== Multi-tenancy provisioning bootstrap (one-time, operator) ==="
	@echo "Creates a least-privilege Postgres provisioner role + scoped OpenBAO"
	@echo "policy so the server can self-provision tenants without holding root."
	@echo "Requires an OpenBAO admin token. For Postgres it either uses a"
	@echo "superuser password (--pg-superuser-password) OR, if none is given"
	@echo "(peer auth -- the Ubuntu default), emits a 0600 SQL file to apply via"
	@echo "'sudo -u postgres psql -f <file>'.  Example:"
	@echo "  make provision-bootstrap ARGS='--bao-token \$$BAO_TOKEN'"
	@$(PYTHON) scripts/provision_bootstrap.py $(ARGS)

# Clean trailing whitespace from Python files (cross-platform)
clean-whitespace: $(VENV_ACTIVATE)
	@echo "Cleaning trailing whitespace from Python files..."
	@$(PYTHON) scripts/clean_whitespace.py

# Python linting
#
# Auto-fix-with-tripwire pattern: ``make lint`` keeps the convenient
# "format my code while you're at it" behavior, but if black actually
# DID reformat anything we exit non-zero so the dev knows to ``git
# add`` + re-commit before pushing.  Previously ``lint-python``
# depended on ``format-python`` and never reported black drift -- black
# would silently rewrite the working tree, pylint would run against
# the already-formatted code, and ``make lint`` reported "passed".
# The dev then commit + pushed the un-formatted version that was
# already staged, and CI's ``black --check`` would reject it.  This
# target now closes that loop: black still runs (so ``make lint``
# doubles as a fix-it command) but a pre-flight ``--check`` decides
# whether to fail at the end.
# Preflight: is black even installed?
#
# ``black --check`` exits non-zero for BOTH "these files need reformatting" and
# "No module named black", and the recipes below discard its stderr -- so a
# machine with no black in the venv was told "[FAIL] black reformatted files in
# your working tree", which was not true and sent the dev hunting for
# formatting drift that did not exist (2026-08-24).  Diagnose the two apart
# BEFORE running the check that cannot.
check-black:
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -c "import black" >nul 2>&1 || ( \
		echo. & \
		echo [FAIL] black is NOT INSTALLED in $(PYTHON). & \
		echo        Nothing was reformatted - the formatter never ran. & \
		echo        Fix: $(PYTHON) -m pip install -c constraints-test.txt -r requirements-dev.txt & \
		echo. & \
		exit /b 1 )
else
	@$(PYTHON) -c "import black" >/dev/null 2>&1 || { \
		echo ""; \
		echo "[FAIL] black is NOT INSTALLED in $(PYTHON)."; \
		echo "       Nothing was reformatted - the formatter never ran."; \
		echo "       Fix: $(PYTHON) -m pip install -c constraints-test.txt -r requirements-dev.txt"; \
		echo ""; \
		exit 1; }
endif

lint-python: $(VENV_ACTIVATE) clean-whitespace check-black
	@echo "=== Python Linting ==="
	@echo "Running black..."
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -m black --check backend/ tests/ >nul 2>&1 & if errorlevel 1 ( \
		$(PYTHON) -m black backend/ tests/ & \
		echo. & \
		echo [FAIL] black reformatted files in your working tree. & \
		echo        The fix was applied locally -- but CI runs & \
		echo        'black --check' against committed code, so you & \
		echo        MUST: git add ^<files^> ^&^& git commit --amend & \
		echo        ^(or a fresh commit^) before pushing. & \
		echo. & \
		exit /b 1 \
	) else ( \
		$(PYTHON) -m black backend/ tests/ \
	)
else
	@$(PYTHON) -m black --check backend/ tests/ >/dev/null 2>&1; \
	black_drift=$$?; \
	$(PYTHON) -m black backend/ tests/; \
	if [ "$$black_drift" != "0" ]; then \
		echo ""; \
		echo "[FAIL] black reformatted files in your working tree."; \
		echo "       The fix was applied locally -- but CI runs"; \
		echo "       'black --check' against committed code, so you"; \
		echo "       MUST: git add <files> && git commit --amend"; \
		echo "       (or a fresh commit) before pushing."; \
		echo ""; \
		exit 1; \
	fi
endif
	@echo "Running pylint..."
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -m pylint backend/ --rcfile=.pylintrc
else
	@$(PYTHON) -m pylint backend/ --rcfile=.pylintrc
endif
	@echo "[OK] Python linting completed"

# TypeScript/React linting
lint-css:
	@echo "=== CSS Linting (stylelint) ==="
	@cd frontend && npm run lint:css
	@echo "[OK] CSS linting completed"

lint-css-fix:
	@echo "=== CSS Auto-fix (stylelint --fix) ==="
	@cd frontend && npm run lint:css:fix
	@echo "[OK] CSS auto-fix completed"

lint-typescript:
	@echo "=== TypeScript/React Linting ==="
	@cd frontend && npm run lint
	@echo "[OK] TypeScript linting completed"

# Version-drift check: every on-disk version marker must equal the
# highest GitHub release tag (queried via curl, never git).  Offline
# runs soft-skip rather than fail so dev workflow isn't blocked.
lint-version:
	@echo "=== Version drift check ==="
	@$(PYTHON) scripts/check_version_drift.py $(if $(SYSMANAGE_RELEASE_VERSION),--version $(SYSMANAGE_RELEASE_VERSION))

# Surgically update drifted version markers to the current GitHub
# release tag.  Leaves changes unstaged.
lint-version-fix:
	@$(PYTHON) scripts/check_version_drift.py --fix

# One command to cut a release, in the ONLY order that works: bump the version
# markers, COMMIT, then TAG that commit, then push.  Cutting the tag first --
# which the old ritual required, because check_version_drift.py resolved the
# version from an already-existing tag -- leaves the tag on the commit BEFORE
# the work, and CI faithfully rebuilds that older tree.
#
#   make release VERSION=3.5.1.26
#   make release VERSION=3.5.1.26 MSG='Fixed OpenBSD and Flatpak'
#   make release VERSION=3.5.1.26 DRY_RUN=1     # run every guard, change nothing
#
# Refuses, loudly and BEFORE touching anything, when VERSION is not four numeric
# parts, when the tag already exists locally or on origin, when the version is
# not strictly newer than the highest tag known, or when an untracked file sits
# under the shipping source tree (git commit -a would silently skip it).
# The logic lives in scripts/release.py so it behaves identically on Windows,
# where make drives cmd.exe and test/grep/sed do not exist.
release:
	@$(PYTHON) scripts/release.py $(if $(VERSION),--version "$(VERSION)") $(if $(MSG),--message "$(MSG)") $(if $(DRY_RUN),--dry-run) $(if $(ALLOW_UNTRACKED),--allow-untracked) $(if $(ALLOW_DIRTY),--allow-dirty) $(if $(YES),--yes) $(if $(SKIP_LINT),--skip-lint)

# make release without `make lint`, and past git's pre-commit and pre-push
# hooks (as restate's force-release).  The same guards and confirmation;
# CI still tests the tagged commit before anything is published.
#   make force-release                      next version (last part + 1)
#   make force-release VERSION=3.5.1.26     an explicit version
.PHONY: release force-release
force-release:
	@$(PYTHON) scripts/release.py --force $(if $(VERSION),--version "$(VERSION)") $(if $(MSG),--message "$(MSG)") $(if $(DRY_RUN),--dry-run) $(if $(ALLOW_UNTRACKED),--allow-untracked) $(if $(ALLOW_DIRTY),--allow-dirty) $(if $(YES),--yes)

# File-length gate: no source file may exceed 1000 lines (scripts/ exempt).
# Uniform across all SysManage repos; complements pylint max-module-lines and the
# eslint max-lines rule, and also covers Cython (.pyx), which pylint cannot lint.
# License-header gate: every source file carries our copyright notice and
# THIS repository's license (AGPL here; proprietary in Pro+, never crossed).
# The fix target adds missing headers and bumps a stale end year; a header
# naming the wrong license is reported for a person to correct.
# The test toolchain stays pinned (constraints-test.txt); see the script's docstring.
lint-test-constraints:
	@$(PYTHON) scripts/check_test_constraints.py

# Every server requirement installs from a prebuilt wheel on amd64 / arm64
# for Python 3.11-3.14, so the .deb needs no compiler (2026-12-16).  Needs
# network access to PyPI.
check-server-wheels:
	@$(PYTHON) scripts/check_server_wheels.py

lint-license-headers:
	@$(PYTHON) scripts/check_license_headers.py

lint-license-headers-fix:
	@$(PYTHON) scripts/check_license_headers.py --fix

lint-file-length:
	@echo "Checking file lengths (max 1000 lines; scripts/ + generated i18n exempt)..."
ifeq ($(OS),Windows_NT)
	@$(PYTHON) scripts/check_file_length.py
else
	@bad=$$(git ls-files '*.py' '*.pyx' '*.pxi' '*.ts' '*.tsx' '*.js' '*.jsx' \
		| grep -vE '(^|/)scripts/|-i18n\.ts$$' \
		| while read f; do \
			[ -f "$$f" ] || continue; \
			n=$$(wc -l < "$$f"); \
			if [ "$$n" -gt 1000 ]; then printf '  %6d  %s\n' "$$n" "$$f"; fi; \
		done); \
	if [ -n "$$bad" ]; then \
		echo "ERROR: source files exceed the 1000-line limit:"; \
		echo "$$bad"; \
		exit 1; \
	fi; \
	echo "[OK] all source files within 1000 lines"
endif

# Combined linting
# The FreeBSD port skeleton is never built by CI -- it is rendered and
# tarballed -- so defects sat in it unnoticed until a 2026-08-07 review ahead of
# a ports-tree submission: pre-2021 $FreeBSD$/Created-by keywords,
# USE_PYTHON=autoplist on a NO_BUILD hand-install port, a 3-line pkg-plist
# against whole staged trees, and MASTER_SITES set alongside USE_GITHUB.  This
# catches that class on Linux.  NOT a substitute for portlint -AC /
# poudriere testport on a real FreeBSD host before submitting upstream.
lint-freebsd-port:
	@$(PYTHON) scripts/check_freebsd_port.py
	@$(PYTHON) scripts/check_freebsd_port.py --port-dir packaging/freebsd-ports/sysutils/sysmanage-canary

# OS freshness audit: are the OS releases in build-targets.yaml still current
# (endoflife.date), do the workflow matrices of sysmanage + sysmanage-agent and
# the sysmanage-docs release lists agree with it, and do the live Copr /
# Launchpad / OBS settings match?  Needs the network; NOT part of `make lint`.
# Runs weekly in .github/workflows/os-freshness.yml.  Expects the agent and
# docs checkouts beside this one (override: OS_FRESHNESS_ARGS="--agent-repo X").
# OBS is read exactly when OBS_USERNAME / OBS_PASSWORD are exported.
.PHONY: os-freshness
os-freshness: $(VENV_ACTIVATE)
	@echo "=== OS freshness audit (build-targets.yaml) ==="
	@$(PYTHON) scripts/check_os_freshness.py $(OS_FRESHNESS_ARGS)

# Post-quantum certificate vendor watch (28.29): fetches every source listed in
# backend/security/data/pq_certificate_vendors.yaml and fails, with numbered
# fix steps, when one changed since it was recorded, an announced date passed,
# or an entry went 90 days unreviewed.  Needs the network; NOT part of
# `make lint`.  Runs weekly in .github/workflows/pq-cert-vendors.yml.
# pq-cert-vendors-record accepts every source as it reads now, after a person
# has read the changes and updated the vendor file.
.PHONY: pq-cert-vendors pq-cert-vendors-record
pq-cert-vendors: $(VENV_ACTIVATE)
	@echo "=== Post-quantum certificate vendor watch ==="
	@$(PYTHON) scripts/check_pq_cert_vendors.py

pq-cert-vendors-record: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/check_pq_cert_vendors.py --record


lint: lint-file-length lint-license-headers lint-test-constraints lint-python lint-typescript lint-css check-engine-codes check-nginx-configs check-msi-guids i18n-validate i18n-placeholders i18n-check-backend i18n-check-msgid-style i18n-check-coverage i18n-check-english i18n-strict i18n-verify i18n-markup i18n-complete i18n-sync-check lint-version check-migrations lint-freebsd-port roadmap-version lint-async-handlers lint-hidden-chars lint-opaque-content lint-malware-self-match lint-harden-runner supply-chain-sync-check sync-cross-tooling-check lint-bundled-components lint-complexity lint-login-only-routes lint-codebase-rules lint-requirements-lock
	@echo "[OK] All linting completed successfully!"

# Guard: the per-platform nginx configs are GENERATED from one template.
# They had already drifted into six platforms serving the console over plaintext
# HTTP on 3000 while FreeBSD served TLS on 443 -- nobody chose that, it is just
# what happens when one file is maintained in eight places.
check-nginx-configs: $(VENV_ACTIVATE)
	@echo "=== nginx config drift check ==="
	@$(PYTHON) scripts/render_nginx_configs.py --check

# WiX rejects duplicate component GUIDs, but only on Windows at MSI build time --
# so a collision costs a full release cycle to discover.  The GUIDs are
# hand-authored and follow a visual pattern, which makes "copy a neighbor and
# advance it" the natural way to add one, and the natural way to collide.
# Guard: a route handler that never awaits must be plain `def` -- as `async def`
# its blocking database calls stall the event loop (production 2026-11-18).
# Today's offenders are on a frozen allowlist that only shrinks.
lint-async-handlers: $(VENV_ACTIVATE)
	@echo "=== async route handlers that never await ==="
	@$(PYTHON) scripts/check_async_handlers.py

lint-async-handlers-prune: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/check_async_handlers.py --prune

.PHONY: lint-async-handlers lint-async-handlers-prune

check-msi-guids: $(VENV_ACTIVATE)
	@echo "=== MSI component GUID uniqueness ==="
	@$(PYTHON) scripts/check_msi_guids.py

# Guard: migrations must be expand-contract (backward-compatible across the
# incremental fleet migration). See docs/migration-expand-contract.md.
# ROADMAP.md's "Current Version:" line names the phase in progress: the first
# phase whose "Phase exit gate" item is unticked.  Read from the ROADMAP alone
# (no git).  It was hand-maintained and sat two to three releases behind.
roadmap-version: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/check_roadmap_version.py

roadmap-version-fix: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/check_roadmap_version.py --fix

.PHONY: roadmap-version roadmap-version-fix

check-migrations: $(VENV_ACTIVATE)
	@echo "=== Migration expand-contract check ==="
	@$(PYTHON) scripts/check_migrations.py

# i18n: extract user-visible t('key', 'fallback') calls and verify every
# referenced key exists in every locale's translation.json.  Missing keys
# fail the build.  Run ``make i18n-seed`` to populate gaps with [TODO]-
# prefixed placeholders before translating.
i18n-validate: $(VENV_ACTIVATE)
	@echo "=== i18n validation ==="
	@$(PYTHON) scripts/i18n_validate.py --validate
	@echo "[OK] i18n validation completed"

i18n-seed: $(VENV_ACTIVATE)
	@echo "=== i18n seeding ==="
	@$(PYTHON) scripts/i18n_validate.py --seed
	@echo "[OK] i18n seed completed"

# Delete locale keys no longer referenced in code.  DESTRUCTIVE and deliberate:
# a key looked up dynamically -- t(`foo.${x}`) -- looks orphaned to the scanner,
# and stripping it silently deletes real translations.  If that is the case, add
# the prefix to DYNAMIC_KEY_PREFIXES in scripts/i18n_validate.py instead.  Kept
# OUT of i18n-fix for exactly that reason.
i18n-strip-orphans: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_validate.py --strip-orphans

i18n-extract: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_validate.py --extract

# Deterministic, network-free placeholder-integrity gate.  Every
# translated value must carry the SAME interpolation tokens ({{var}},
# {var}, %s, %(x)s, <tags>) as its English source.  Untranslated
# ``[TODO]`` values still carry the source tokens, so this passes today
# and is part of the default ``lint`` target -- it catches a machine
# translator mangling a placeholder, which would be a runtime bug.
# Strict gate: a translation that is byte-identical to its English source, or
# that has gone stale because the English was edited after it was translated.
# Neither is visible to i18n-validate (key present) or i18n-complete (not
# [TODO]) -- a 2026-08 audit found 2,733 English-passthrough values across the
# four repos with every gate green.  Escape hatch: i18n-allow.txt.
# Guard: the ENGLISH catalog must translate English to itself.
# On 2026-08-13, 347 entries in the agent's en.po had msgstrs belonging to other
# msgids -- "Error detecting antivirus" rendered as "Error detecting partitions"
# -- and because `make translate` translates the English msgstr, all 13 locales
# inherited the wrong message. Every existing gate asks "is anything missing?";
# the file was 100%% complete. Completeness was never the problem.
i18n-check-english:
	@echo "=== i18n English identity check ==="
	@$(PYTHON) scripts/i18n_check_english_identity.py

# Structure gate. i18n-validate asks "is the key there?", the completeness gates
# ask "is it non-empty?", i18n-strict asks "is it English or stale?" -- none of
# them looks at the MARKUP, so a translation that dropped its <code>/<strong>
# tags passes them all and renders wrongly only for readers of that language.
# 660 such values were found in sysmanage-docs on 2026-08-14.
i18n-markup: $(VENV_ACTIVATE)
	@echo "=== i18n markup (tags preserved from English) ==="
	@$(PYTHON) scripts/i18n_check_markup.py
	@echo "[OK] i18n markup gate passed"

# Translation verifier (scripts/i18n_verify.py).  i18n-strict and its siblings
# each catch one KIND of bad translation found in the past; this one asks the
# opposite question -- has every translated value been PROVEN good?  It fails
# on any value that is not in the ledger (.i18n-verified) for its exact
# English + translation, or that fails the deterministic checks
# (scripts/i18n_quality.py: English left in, list literals, pipeline markers,
# broken placeholders).  i18n-verify-run fills the ledger and needs the GPU
# translation service; `make translate` runs it on what it writes.
i18n-verify: $(VENV_ACTIVATE)
	@echo "=== i18n verify (every translation proven, not merely defect-free) ==="
	@$(PYTHON) scripts/i18n_verify.py

i18n-verify-run: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_verify.py --service "$(SERVICE)"

# Leaked seeding placeholders ([MISSING:key], and its translations) in every
# locale file of sysmanage and the sibling repos.  A phase exit criterion.
i18n-missing-audit: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_missing_audit.py

i18n-strict: $(VENV_ACTIVATE)
	@echo "=== i18n strict (English-identical + stale) ==="
	@$(PYTHON) scripts/i18n_strict.py
	@echo "[OK] i18n strict gate passed"

i18n-placeholders: $(VENV_ACTIVATE)
	@echo "=== i18n placeholder integrity ==="
	@$(PYTHON) scripts/i18n_check_translations.py --placeholders
	@echo "[OK] i18n placeholder integrity verified"

# Full translation-completeness gate: fails while any ``[TODO]`` string
# remains.  NOT in ``lint`` yet (295 strings/locale still to translate).
# Once ``make i18n-translate`` has populated the locales on the local
# model rig, switch the ``lint`` line above from ``i18n-placeholders`` to
# ``i18n-check`` to make untranslated strings a hard CI failure.
i18n-check: $(VENV_ACTIVATE)
	@echo "=== i18n completeness + placeholder check ==="
	@$(PYTHON) scripts/i18n_check_translations.py
	@echo "[OK] i18n translations complete and consistent"

# Offline i18n COMPLETENESS gate -- the SAME check CI runs (i18n_backfill --check),
# but with no translation service required (polib only; frontend JSON + backend
# .po).  Wired into ``lint`` so ``make lint`` and the pre-push hook catch
# untranslated strings BEFORE a push, instead of failing in GitHub Actions.
# A new ``_()`` / ``t()`` string with no translation now fails locally.
i18n-complete: $(VENV_ACTIVATE)
	@echo "=== i18n completeness (offline -- no translation service) ==="
	@$(PYTHON) scripts/translation-service/i18n_backfill.py --project frontend --check
	@$(PYTHON) scripts/translation-service/i18n_backfill.py --project backend --check
	@echo "[OK] i18n complete -- every locale fully translated"

# Machine-translate the [TODO]-seeded strings via a LOCAL OpenAI-compatible
# endpoint (vLLM/Ollama/llama.cpp).  Runs on the operator's GPU rig, not
# in CI; zero external API tokens.  Override the endpoint with
# I18N_LLM_BASE_URL / I18N_LLM_MODEL.  LANG=all (default) or LANG=<code>.
LANG ?= all
i18n-translate: $(VENV_ACTIVATE)
	@echo "=== i18n machine translation (local model) ==="
	@$(PYTHON) scripts/i18n_translate.py --lang $(LANG)
	@$(MAKE) i18n-placeholders

# Local round-trip QA: sample translated strings, back-translate, and
# flag semantic drift for human review.  Local model only; not a CI gate.
i18n-backtranslate: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_backtranslate.py --lang $(LANG) --sample 25

# ---- Backend (gettext) i18n cycle -------------------------------------------
# The backend translates via gettext: user-facing strings are wrapped in _( ),
# extracted into per-language .po catalogs, and compiled to runtime .mo.  UNLIKE
# the frontend (where t('key','English') carries its own inline fallback), a
# backend string that is NOT in the catalog silently renders English in EVERY
# locale -- so the catalog MUST be kept in sync with the code.  Workflow after
# adding or changing any _("..."):
#     make i18n-extract-backend                                  # code _() -> .po (new msgids = gaps)
#     make translate TRANSLATE_PROJECTS=backend SERVICE=http://<beast>:8765   # fill the gaps
#     make i18n-compile-backend                                  # .po -> runtime .mo
BACKEND_I18N       := backend/i18n/locales
BACKEND_I18N_LANGS := en ar de es fr hi it ja ko nl pt ru zh_CN zh_TW
BACKEND_I18N_SRC    = $(shell find backend -name '*.py' -not -path '*/test*' -not -path '*/__pycache__/*')

i18n-extract-backend:
ifeq ($(OS),Windows_NT)
	@echo [skip] i18n-extract-backend needs GNU gettext (xgettext/msgmerge/msgen); run on Linux/macOS or CI.
else
	@command -v xgettext >/dev/null 2>&1 && command -v msgmerge >/dev/null 2>&1 && command -v msgen >/dev/null 2>&1 || { echo "ERROR: GNU gettext tools (xgettext/msgmerge/msgen) required -- apt install gettext"; exit 1; }
	@echo "=== extracting backend _() strings -> messages.pot ==="
	@# --package-name / --msgid-bugs-address only set .pot header fields and need
	@# GNU gettext >= 0.19; NetBSD's base xgettext is older and rejects them.  They
	@# don't affect the extracted msgids, so pass them only when supported.
	@if xgettext --help 2>/dev/null | grep -q -- '--package-name'; then \
		xgettext --language=Python --keyword=_ --keyword=N_ --keyword=ngettext:1,2 --from-code=UTF-8 \
			--package-name=SysManage --msgid-bugs-address=" " \
			-o $(BACKEND_I18N)/messages.pot $(BACKEND_I18N_SRC); \
	else \
		echo "[INFO] xgettext too old for --package-name (e.g. NetBSD base gettext) - extracting without .pot header metadata"; \
		xgettext --language=Python --keyword=_ --keyword=N_ --keyword=ngettext:1,2 --from-code=UTF-8 \
			-o $(BACKEND_I18N)/messages.pot $(BACKEND_I18N_SRC); \
	fi
	@# --no-fuzzy-matching: never guess a translation onto a changed string.
	@# An unmatched/changed string becomes an EMPTY gap (which `make translate`
	@# fills accurately) rather than a fuzzy guess that msgfmt would drop from the
	@# .mo (silently rendering English) -- the exact bug this whole cycle prevents.
	@for l in $(BACKEND_I18N_LANGS); do \
		msgmerge --update --backup=none --quiet --no-fuzzy-matching \
			$(BACKEND_I18N)/$$l/LC_MESSAGES/messages.po $(BACKEND_I18N)/messages.pot; \
	done
	@msgen $(BACKEND_I18N)/en/LC_MESSAGES/messages.po -o $(BACKEND_I18N)/en/LC_MESSAGES/messages.po
	@echo "[OK] backend msgids extracted + merged into all $(words $(BACKEND_I18N_LANGS)) catalogs."
	@echo "     Next: make translate TRANSLATE_PROJECTS=backend SERVICE=http://<beast>:8765 && make i18n-compile-backend"
endif

i18n-compile-backend:
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -c "import polib" >nul 2>&1 || $(PYTHON) -m pip install --quiet --disable-pip-version-check polib==1.2.0
	@$(foreach l,$(BACKEND_I18N_LANGS),$(PYTHON) -c "import polib,sys; polib.pofile(sys.argv[1]).save_as_mofile(sys.argv[2])" $(BACKEND_I18N)/$(l)/LC_MESSAGES/messages.po $(BACKEND_I18N)/$(l)/LC_MESSAGES/messages.mo && )echo [OK] compiled backend .mo for all locales (polib).
else
	@if command -v msgfmt >/dev/null 2>&1; then \
		for l in $(BACKEND_I18N_LANGS); do \
			msgfmt -o $(BACKEND_I18N)/$$l/LC_MESSAGES/messages.mo $(BACKEND_I18N)/$$l/LC_MESSAGES/messages.po; \
		done; \
		echo "[OK] compiled backend .mo for all locales (msgfmt)."; \
	else \
		PYB=$$(command -v python3 || command -v python3.14 || command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python); \
		[ -n "$$PYB" ] || { echo "ERROR: need msgfmt OR python3+polib to compile .mo"; exit 1; }; \
		$$PYB -c "import polib" 2>/dev/null || $$PYB -m pip install --quiet --disable-pip-version-check polib==1.2.0; \
		for l in $(BACKEND_I18N_LANGS); do \
			$$PYB -c "import polib,sys; polib.pofile(sys.argv[1]).save_as_mofile(sys.argv[2])" \
				$(BACKEND_I18N)/$$l/LC_MESSAGES/messages.po $(BACKEND_I18N)/$$l/LC_MESSAGES/messages.mo; \
		done; \
		echo "[OK] compiled backend .mo for all locales (polib fallback)."; \
	fi
endif

# Compile backend .mo from the committed .po BEFORE any package is built -- every
# installer payload copies backend/i18n/locales/, and .mo is gitignored (never
# committed).  Declared as an EXTRA prerequisite on each installer (Make merges
# prerequisites across rules; the recipes live at their definitions below), so a
# single line protects every packaging path without touching their bodies.
.PHONY: i18n-extract-backend i18n-compile-backend i18n-check-backend i18n-fix
installer installer-deb installer-rpm-centos installer-rpm-opensuse installer-alpine installer-openbsd installer-freebsd installer-macos installer-netbsd installer-msi-x64 installer-msi-arm64: i18n-compile-backend

# CI gate: every _() string in the code must already be in the catalog.  If a
# contributor adds a string without running i18n-extract-backend, it would ship
# untranslated -- so fail the build.  Network-free.  Pairs with `translate-check`
# (which fails on any empty msgstr, i.e. extracted-but-not-translated).
i18n-check-backend:
ifeq ($(OS),Windows_NT)
	@echo [skip] i18n-check-backend needs GNU gettext (xgettext/msgcmp); enforced on Linux/CI.
else
	@command -v xgettext >/dev/null 2>&1 && command -v msgcmp >/dev/null 2>&1 || { echo "[skip] i18n-check-backend: GNU gettext not installed (apt install gettext) -- skipped"; exit 0; }
	@xgettext --language=Python --keyword=_ --keyword=N_ --keyword=ngettext:1,2 --from-code=UTF-8 \
		-o /tmp/sysmanage-backend-i18n.pot $(BACKEND_I18N_SRC) 2>/dev/null
	@msgcmp --use-untranslated $(BACKEND_I18N)/en/LC_MESSAGES/messages.po /tmp/sysmanage-backend-i18n.pot >/dev/null 2>&1 \
		|| { echo "FAIL: backend code has _() strings missing from the catalog -- run 'make i18n-extract-backend'"; exit 1; }
	@echo "[OK] backend catalog is in sync with code."
endif

# Gate the SHAPE of backend gettext msgids.  i18n-check-backend (msgcmp) can
# only compare msgids that xgettext actually extracted, so it is blind to the
# two ways a string never gets extracted at all: a lookup key used as the
# msgid, and a msgid that is not a string literal.  Both render untranslated --
# or worse, leak the raw key -- in every locale, with every other gate green.
# The extractor must SEE every file with translatable text.  Every other i18n
# gate compares the catalog to the extractor's own output, so none of them can
# notice a file the extractor never read.
i18n-check-coverage: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_check_coverage.py

i18n-check-msgid-style: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/i18n_check_msgid_style.py \
		--source-root backend --locales $(BACKEND_I18N)

# Comprehensive security analysis (default)
security: security-full

# Show upgrade recommendations by checking outdated packages
security-upgrades: $(VENV_ACTIVATE)
	@echo "=== Security Upgrade Recommendations ==="
	@echo "Current versions of security-critical packages:"
	@$(PYTHON) -m pip list | grep -E "(cryptography|aiohttp|black|bandit|websockets|PyYAML|SQLAlchemy|alembic|safety|fastapi|starlette|jinja2|python-multipart|setuptools)"
	@echo ""
	@echo "Checking for outdated packages..."
	@$(PYTHON) -m pip list --outdated --format=columns 2>/dev/null | grep -E "(cryptography|aiohttp|black|bandit|websockets|PyYAML|SQLAlchemy|alembic|safety|fastapi|starlette|jinja2|python-multipart|setuptools)" || echo "All security packages are up to date"
	@echo ""
	@echo "For detailed vulnerability info, check:"
	@echo "  https://platform.safetycli.com/codebases/sysmanage/findings?branch=main"

# Comprehensive security analysis - all tools
security-full: test-lucky13 security-python security-frontend security-secrets
	@echo "[OK] Comprehensive security analysis completed!"

# Semgrep registry packs: GATING, here and in CI.  The pack list, the file
# list (.semgrep/scan-paths.txt minus .gitignore / .semgrepignore) and the
# PATH handling live in scripts/run_semgrep_packs.py, identical in every
# repository (ROADMAP 28.31: the repos ran 10 / 7 / 7 packs over different
# scopes, and CI ran none of them as a gate).  The script puts the venv's own
# bin directory first on PATH: semgrep re-executes ``pysemgrep`` by name, and
# without that a pipx semgrep in ~/.local/bin answered instead of the pinned one.
# ``semgrep ci`` (the Pro cloud engine) times out on large scans, so it stays
# ADVISORY (``|| true``): SEMGREP_APP_TOKEN adds it as enrichment on top of
# the gate.  Honors inline ``# nosemgrep`` either way.
ifeq ($(OS),Windows_NT)
security-semgrep:
else
# Semgrep gets its OWN venv (requirements-semgrep.txt): every semgrep release
# pins pyjwt~=2.13.0, and co-installed in the application venv that held the
# server's PyJWT on a CVE-affected version.  Rebuilt when the pin file changes.
$(SEMGREP): requirements-semgrep.txt
	@echo "Creating the semgrep tool venv ($(SEMGREP_VENV))..."
	@$(PYTHON3) -m venv $(SEMGREP_VENV)
	@$(SEMGREP_VENV)/bin/pip install --quiet --require-hashes -r requirements-lock-pip.txt
	@$(SEMGREP_VENV)/bin/pip install --quiet -r requirements-semgrep.txt
	@touch $@

security-semgrep: $(SEMGREP)
endif
	@echo "Running Semgrep static analysis (its own venv)..."
	@echo "Tip: export SEMGREP_APP_TOKEN to add the Pro cloud engine as advisory enrichment."
ifeq ($(OS),Windows_NT)
	@$(PYTHON) scripts/run_semgrep_packs.py --semgrep $(SEMGREP)
	-@if defined SEMGREP_APP_TOKEN ($(SEMGREP) ci) else (echo "Set SEMGREP_APP_TOKEN for the advisory Pro cloud scan")
else
	@$(PYTHON) scripts/run_semgrep_packs.py --semgrep $(SEMGREP)
	@if [ -n "$$SEMGREP_APP_TOKEN" ]; then \
		echo "Adding Semgrep CI (Pro rules + supply chain) as advisory enrichment..."; \
		PATH="$(CURDIR)/$(SEMGREP_VENV)/bin:$$PATH" $(SEMGREP) ci || true; \
	fi
endif

# Isolated venv for ``safety`` (requirements-safety.txt), the way semgrep has
# .venv-semgrep: safety 3.8.x requires filelock<4.0, and co-installed in .venv
# that held the application venv on a filelock with ~40 advisories, failing the
# pip-audit gate on the scanner's dependency rather than ours.  The marker file
# rebuilds it only when requirements-safety.txt changes.
.safety-venv: requirements-safety.txt
ifeq ($(OS),Windows_NT)
	@echo Creating the safety tool venv ($(SAFETY_VENV))...
	@if not exist $(SAFETY_VENV) python -m venv $(SAFETY_VENV)
	@$(SAFETY_PY) -m pip install --quiet --require-hashes -r requirements-lock-pip.txt
	@$(SAFETY_PY) -m pip install --quiet -r requirements-safety.txt
	@type nul > .safety-venv
else
	@echo "Creating the safety tool venv ($(SAFETY_VENV))..."
	@test -d $(SAFETY_VENV) || $(PYTHON3) -m venv $(SAFETY_VENV)
	@$(SAFETY_PY) -m pip install --quiet --require-hashes -r requirements-lock-pip.txt >/dev/null 2>&1 || true
	@$(SAFETY_PY) -m pip install --quiet -r requirements-safety.txt
	@touch .safety-venv
endif

# Python security analysis (Bandit + Safety)
security-python: $(VENV_ACTIVATE) .safety-venv
	@echo "=== Python Security Analysis ==="
	@echo "Running Bandit static security analysis..."
ifeq ($(OS),Windows_NT)
	@$(PYTHON) -m bandit -r backend/ -f screen -x backend/tests/ --severity-level medium
else
	@$(PYTHON) -m bandit -r backend/ -f screen -x backend/tests/ --severity-level medium
endif
	@echo ""
	@$(MAKE) security-semgrep
	@echo ""
	@echo "Running the backdoor Semgrep rules (.semgrep/backdoor.yml)..."
	@$(MAKE) lint-backdoor
	@echo ""
	@echo "Running Safety dependency vulnerability scan (its own venv)..."
ifeq ($(OS),Windows_NT)
	@$(SAFETY_PY) -m safety scan --output screen
	@echo ""
	@echo "=== Current dependency versions (for upgrade reference) ==="
	-@$(PYTHON) -m pip list | grep -E "(cryptography|aiohttp|black|bandit|websockets|PyYAML|SQLAlchemy|alembic|safety|fastapi|starlette|jinja2|python-multipart|setuptools)" || echo "Package list completed"
else
	@$(SAFETY_PY) -m safety scan --output screen
	@echo ""
	@echo "=== Current dependency versions (for upgrade reference) ==="
	@$(PYTHON) -m pip list | grep -E "(cryptography|aiohttp|black|bandit|websockets|PyYAML|SQLAlchemy|alembic|safety|fastapi|starlette|jinja2|python-multipart|setuptools)" || echo "Package list completed"
endif
	@echo ""
	@echo "Running the dependency gate (requirements met + pip-audit of this environment)..."
	@$(PYTHON) scripts/check_python_deps.py --strict
	@echo "Running OSV-Scanner over the shipped lockfiles (gating; exceptions in osv-scanner.toml)..."
	@$(MAKE) --no-print-directory lint-osv-shipped
	@echo ""
	@echo "Note: Check Safety web UI at https://platform.safetycli.com/codebases/sysmanage/findings?branch=main"
	@echo "      for specific version upgrade recommendations when vulnerabilities are found."
	@echo "[OK] Python security analysis completed"

# Frontend security analysis (ESLint security plugins)
# Both GATING, as in CI's security.yml (ROADMAP 28.31 fix wave 2): the
# security ESLint at zero errors and warnings, and npm audit at high and
# above with the reviewed, expiring exceptions in frontend/.npm-audit-ignore.yml.
security-frontend: $(VENV_ACTIVATE)
	@echo "=== Frontend Security Analysis ==="
	@echo "Running ESLint security scanning..."
	@cd frontend && npx eslint --config eslint.security.config.js --max-warnings 0 src/
	@echo "Running npm audit (high and above)..."
	@$(PYTHON) scripts/check_npm_audit.py
	@echo "[OK] Frontend security analysis completed"

# Secrets detection (basic pattern matching)
security-secrets:
	@echo "=== Secrets Detection ==="
	@echo "Scanning for potential secrets and credentials..."
ifeq ($(OS),Windows_NT)
	@echo "Checking for common secret patterns..."
	@powershell -Command "Get-ChildItem -Recurse -File -Exclude '*.pyc' | Where-Object { $$_.DirectoryName -notmatch '(\\.git|\\.venv|\\node_modules|\\__pycache__|\\build)' } | Select-String -Pattern '(password|secret|key|token)\s*[:=]\s*[\x27\x22][^\x27\x22\s]{8,}' -AllMatches" || echo "No obvious secrets found in patterns"
	@echo ""
	@echo "Checking for hardcoded API keys..."
	@powershell -Command "Get-ChildItem -Recurse -File -Exclude '*.pyc' | Where-Object { $$_.DirectoryName -notmatch '(\\.git|\\.venv|\\node_modules|\\__pycache__|\\build)' } | Select-String -Pattern '(api_?key|access_?token|auth_?token)\s*[:=]\s*[\x27\x22][A-Za-z0-9+/=]{20,}' -AllMatches" || echo "No obvious API keys found"
	@echo ""
	@echo "Checking for AWS credentials..."
	@powershell -Command "Get-ChildItem -Recurse -File -Exclude '*.pyc' | Where-Object { $$_.DirectoryName -notmatch '(\\.git|\\.venv|\\node_modules|\\__pycache__|\\build)' } | Select-String -Pattern '(AKIA[0-9A-Z]{16}|aws_secret_access_key)' -AllMatches" || echo "No AWS credentials found"
else
	@echo "Checking for common secret patterns..."
	@grep -r -i --exclude-dir=.git --exclude-dir=node_modules --exclude-dir=.venv --exclude-dir=__pycache__ --exclude-dir=build --exclude="*.pyc" -E "(password|secret|key|token)\s*[:=]\s*['\"][^'\"\s]{8,}" . || echo "No obvious secrets found in patterns"
	@echo ""
	@echo "Checking for hardcoded API keys..."
	@grep -r -i --exclude-dir=.git --exclude-dir=node_modules --exclude-dir=.venv --exclude-dir=__pycache__ --exclude-dir=build --exclude="*.pyc" -E "(api_?key|access_?token|auth_?token)\s*[:=]\s*['\"][A-Za-z0-9+/=]{20,}" . || echo "No obvious API keys found"
	@echo ""
	@echo "Checking for AWS credentials..."
	@grep -r -i --exclude-dir=.git --exclude-dir=node_modules --exclude-dir=.venv --exclude-dir=__pycache__ --exclude-dir=build --exclude="*.pyc" -E "(AKIA[0-9A-Z]{16}|aws_secret_access_key)" . || echo "No AWS credentials found"
endif
	@echo "[OK] Basic secrets detection completed"

# SonarQube/SonarCloud scan
sonarqube-scan: $(VENV_ACTIVATE)
	@echo "=== SonarQube/SonarCloud Scan ==="
	@if ! command -v sonar-scanner >/dev/null 2>&1; then \
		echo "ERROR: sonar-scanner not found. Install with: make install-sonar-scanner"; \
		echo "Or download from: https://docs.sonarqube.org/latest/analyzing-source-code/scanners/sonarscanner/"; \
		exit 1; \
	fi
	@if [ ! -f sonar-project.properties ]; then \
		echo "ERROR: sonar-project.properties not found"; \
		exit 1; \
	fi
	@echo "Running SonarQube scanner..."
	@if [ -n "$$SONAR_TOKEN" ]; then \
		echo "Using SonarCloud with SONAR_TOKEN..."; \
		sonar-scanner -Dsonar.host.url=https://sonarcloud.io -Dsonar.token=$$SONAR_TOKEN; \
	elif [ -n "$$SONAR_HOST_URL" ]; then \
		echo "Using custom SonarQube server at $$SONAR_HOST_URL..."; \
		sonar-scanner -Dsonar.host.url=$$SONAR_HOST_URL; \
	elif curl -s --connect-timeout 2 http://localhost:9000/api/system/status >/dev/null 2>&1; then \
		echo "Found local SonarQube server at localhost:9000..."; \
		sonar-scanner -Dsonar.host.url=http://localhost:9000; \
	elif command -v docker >/dev/null 2>&1; then \
		echo "No SonarQube server found. Starting temporary Docker container..."; \
		docker run -d --name sonarqube-temp -p 9000:9000 sonarqube:lts-community || true; \
		echo "Waiting for SonarQube to start (this may take 1-2 minutes)..."; \
		for i in $$(seq 1 60); do \
			if curl -s --connect-timeout 2 http://localhost:9000/api/system/status 2>/dev/null | grep -q '"status":"UP"'; then \
				echo "SonarQube is ready!"; \
				break; \
			fi; \
			if [ $$i -eq 60 ]; then \
				echo "ERROR: SonarQube failed to start. Check: docker logs sonarqube-temp"; \
				exit 1; \
			fi; \
			sleep 2; \
		done; \
		sonar-scanner -Dsonar.host.url=http://localhost:9000; \
		echo "Note: SonarQube container 'sonarqube-temp' is still running."; \
		echo "Stop with: docker stop sonarqube-temp && docker rm sonarqube-temp"; \
	else \
		echo ""; \
		echo "ERROR: No SonarQube server available."; \
		echo ""; \
		echo "Options:"; \
		echo "  1. Use SonarCloud (recommended):"; \
		echo "     - Sign up at https://sonarcloud.io"; \
		echo "     - Import this project"; \
		echo "     - Generate a token and run: export SONAR_TOKEN=your_token"; \
		echo ""; \
		echo "  2. Start local SonarQube with Docker:"; \
		echo "     docker run -d --name sonarqube -p 9000:9000 sonarqube:lts-community"; \
		echo ""; \
		echo "  3. Install Docker to enable automatic local scanning"; \
		echo ""; \
		exit 1; \
	fi
	@echo "[OK] SonarQube scan completed"

# Install SonarQube scanner (helper target)
install-sonar-scanner:
	@echo "=== Installing SonarQube Scanner ==="
	@case "$$(uname -s)" in \
		Linux) \
			if command -v apt-get >/dev/null 2>&1; then \
				echo "Installing via apt..."; \
				sudo apt-get update && sudo apt-get install -y unzip; \
			fi; \
			echo "Downloading SonarScanner..."; \
			curl -sSL -o /tmp/sonar-scanner.zip https://binaries.sonarsource.com/Distribution/sonar-scanner-cli/sonar-scanner-cli-5.0.1.3006-linux.zip; \
			unzip -o /tmp/sonar-scanner.zip -d /tmp/; \
			sudo mv /tmp/sonar-scanner-5.0.1.3006-linux /opt/sonar-scanner; \
			sudo ln -sf /opt/sonar-scanner/bin/sonar-scanner /usr/local/bin/sonar-scanner; \
			rm /tmp/sonar-scanner.zip; \
			;; \
		Darwin) \
			if command -v brew >/dev/null 2>&1; then \
				brew install sonar-scanner; \
			else \
				echo "Install Homebrew first, then run: brew install sonar-scanner"; \
				exit 1; \
			fi; \
			;; \
		*) \
			echo "Please install sonar-scanner manually from:"; \
			echo "https://docs.sonarqube.org/latest/analyzing-source-code/scanners/sonarscanner/"; \
			exit 1; \
			;; \
	esac
	@echo "[OK] SonarScanner installed"

# Native SonarQube install location + systemd service.  Defaults match a manual
# /opt install managed by systemd; override if yours differs, e.g.:
#   make sonarqube-update-install SONARQUBE_HOME=/opt/sonarqube SONARQUBE_SERVICE=sonar
SONARQUBE_HOME ?= /opt/sonarqube-home
SONARQUBE_SERVICE ?= sonarqube
# Fallback sonar-scanner-cli version (the step auto-resolves the latest; this is
# only used if that lookup is unavailable).
SONAR_SCANNER_VERSION ?= 6.2.1.4610

# Update the LOCAL *native* SonarQube server to the latest Community Build, then
# the sonar-scanner CLI.  The server step resolves the latest version at runtime
# and ABORTS (never guesses) if it can't; it backs up the current install by
# rename (no extra disk), preserves conf/ (DB connection) + custom plugins, and
# restarts via systemd.  Needs sudo (systemctl + writes under SONARQUBE_HOME).
sonarqube-update-install:
	@echo "=== Update native SonarQube (server + scanner CLI) ==="
	@echo ""
	@echo "--- 1/2: SonarQube server (native install at $(SONARQUBE_HOME)) ---"
	@set -e; \
	if ! command -v systemctl >/dev/null 2>&1; then \
		echo "No systemd (systemctl) found -- skipping native server update."; \
	elif [ ! -d "$(SONARQUBE_HOME)" ]; then \
		echo "ERROR: $(SONARQUBE_HOME) not found. Set SONARQUBE_HOME=<your install dir>."; exit 1; \
	else \
		if ! command -v unzip >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then \
			sudo apt-get update && sudo apt-get install -y unzip; \
		fi; \
		UC="https://downloads.sonarsource.com/sonarqube/update/update-center.properties"; \
		PROPS=$$(curl -fsSL "$$UC" 2>/dev/null); \
		if [ -z "$$PROPS" ]; then echo "ERROR: could not fetch SonarQube update-center.properties (network?). Aborting -- not guessing."; exit 1; fi; \
		LATEST=$$(echo "$$PROPS" | grep 'description=Latest Community Build version' | sed 's/.description=.*//' | sort -V | tail -1); \
		LATEST_FULL=$$(echo "$$PROPS" | grep "^$$LATEST.downloadUrl=" | grep -oE 'sonarqube-[0-9.]+\.zip' | head -1 | sed 's/sonarqube-//; s/\.zip$$//'); \
		if [ -z "$$LATEST" ] || [ -z "$$LATEST_FULL" ]; then echo "ERROR: could not resolve latest version from update-center. Aborting -- not guessing."; exit 1; fi; \
		URL="https://binaries.sonarsource.com/Distribution/sonarqube/sonarqube-$$LATEST_FULL.zip"; \
		CURRENT=$$(curl -fsS http://localhost:9000/api/server/version 2>/dev/null || echo "unknown"); \
		CURRENT_MM=$$(echo "$$CURRENT" | cut -d. -f1,2); \
		echo "Running version:   $$CURRENT"; \
		echo "Latest available:  $$LATEST_FULL"; \
		if [ "$$CURRENT_MM" = "$$LATEST" ]; then echo "Already on the latest Community Build ($$LATEST). Nothing to do."; else \
			printf "Stop %s, back up %s, and replace it with $$LATEST_FULL? [y/N] " "$(SONARQUBE_SERVICE)" "$(SONARQUBE_HOME)"; \
			read ans; case "$$ans" in [yY]*) ;; *) echo "Server update declined."; exit 0;; esac; \
			OWNER=$$(stat -c '%U:%G' "$(SONARQUBE_HOME)"); \
			echo "Downloading sonarqube-$$LATEST_FULL.zip..."; \
			curl -fSL -o /tmp/sonarqube-$$LATEST_FULL.zip "$$URL"; \
			rm -rf /tmp/sonarqube-$$LATEST_FULL; unzip -q /tmp/sonarqube-$$LATEST_FULL.zip -d /tmp/; \
			echo "Stopping $(SONARQUBE_SERVICE)..."; sudo systemctl stop $(SONARQUBE_SERVICE); \
			BACKUP=$(SONARQUBE_HOME).bak-$$(date +%Y%m%d-%H%M%S); \
			sudo mv "$(SONARQUBE_HOME)" "$$BACKUP"; echo "Backed up old install to $$BACKUP"; \
			sudo mv /tmp/sonarqube-$$LATEST_FULL "$(SONARQUBE_HOME)"; \
			sudo cp -f "$$BACKUP/conf/sonar.properties" "$(SONARQUBE_HOME)/conf/sonar.properties"; \
			[ -f "$$BACKUP/conf/wrapper.conf" ] && sudo cp -f "$$BACKUP/conf/wrapper.conf" "$(SONARQUBE_HOME)/conf/wrapper.conf" || true; \
			for p in "$$BACKUP"/extensions/plugins/*.jar; do [ -e "$$p" ] && sudo cp -f "$$p" "$(SONARQUBE_HOME)/extensions/plugins/"; done; \
			sudo chown -R "$$OWNER" "$(SONARQUBE_HOME)"; rm -f /tmp/sonarqube-$$LATEST_FULL.zip; \
			echo "Reloading systemd (unit files changed on disk)..."; sudo systemctl daemon-reload; \
			echo "Starting $(SONARQUBE_SERVICE)..."; sudo systemctl start $(SONARQUBE_SERVICE); \
			echo "Waiting for the SonarQube web API..."; \
			i=0; while [ $$i -lt 60 ]; do ST=$$(curl -fsS http://localhost:9000/api/system/status 2>/dev/null | grep -oE '"status":"[A-Z_]+"' | cut -d'"' -f4); { [ -n "$$ST" ] && [ "$$ST" != "STARTING" ] && [ "$$ST" != "DOWN" ]; } && break; printf '.'; sleep 5; i=$$((i+1)); done; echo ""; \
			if [ "$$ST" = "DB_MIGRATION_NEEDED" ]; then echo "Running one-time database migration (clears the 'under maintenance' screen)..."; curl -fsS -X POST http://localhost:9000/api/system/migrate_db >/dev/null 2>&1 || true; i=0; while [ $$i -lt 120 ]; do ST=$$(curl -fsS http://localhost:9000/api/system/status 2>/dev/null | grep -oE '"status":"[A-Z_]+"' | cut -d'"' -f4); { [ "$$ST" = "UP" ] || [ "$$ST" = "STATUS_ERROR" ]; } && break; printf '.'; sleep 5; i=$$((i+1)); done; echo ""; fi; \
			if [ "$$ST" = "UP" ]; then echo "[OK] SonarQube $$LATEST_FULL is UP at http://localhost:9000"; else echo "SonarQube status='$$ST' - not UP.  The reason, from $(SONARQUBE_HOME)/logs/sonar.log:"; sudo grep -hE 'MessageException|ERROR' $(SONARQUBE_HOME)/logs/sonar.log 2>/dev/null | tail -3; echo "Fix that, then: sudo systemctl restart $(SONARQUBE_SERVICE) (a low-disk refusal: free space, or add sonar.search.javaAdditionalOpts=-Dcluster.routing.allocation.disk.threshold_enabled=false to $(SONARQUBE_HOME)/conf/sonar.properties)"; fi; \
			echo "Rollback: sudo systemctl stop $(SONARQUBE_SERVICE) && sudo rm -rf $(SONARQUBE_HOME) && sudo mv $$BACKUP $(SONARQUBE_HOME) && sudo systemctl daemon-reload && sudo systemctl start $(SONARQUBE_SERVICE)"; \
			echo "Once verified: sudo rm -rf $$BACKUP"; \
		fi; \
	fi
	@echo ""
	@echo "--- 2/2: sonar-scanner CLI ---"
	@case "$$(uname -s)" in \
		Linux) \
			if ! command -v unzip >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then \
				sudo apt-get update && sudo apt-get install -y unzip; \
			fi; \
			echo "Resolving latest sonar-scanner-cli version..."; \
			VER=$$(curl -fsSL "https://binaries.sonarsource.com/?prefix=Distribution/sonar-scanner-cli/" 2>/dev/null | grep -oE 'sonar-scanner-cli-[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+-linux-x64\.zip' | sed -E 's/.*cli-(.*)-linux-x64\.zip/\1/' | sort -V | uniq | tail -1); \
			if [ -z "$$VER" ]; then VER="$(SONAR_SCANNER_VERSION)"; echo "Auto-resolve failed; using pinned $$VER"; else echo "Latest is $$VER"; fi; \
			echo "Downloading sonar-scanner-cli $$VER..."; \
			curl -fSL -o /tmp/sonar-scanner.zip "https://binaries.sonarsource.com/Distribution/sonar-scanner-cli/sonar-scanner-cli-$$VER-linux-x64.zip"; \
			unzip -o -q /tmp/sonar-scanner.zip -d /tmp/; \
			sudo rm -rf /opt/sonar-scanner; \
			sudo mv "/tmp/sonar-scanner-$$VER-linux-x64" /opt/sonar-scanner; \
			sudo ln -sf /opt/sonar-scanner/bin/sonar-scanner /usr/local/bin/sonar-scanner; \
			rm -f /tmp/sonar-scanner.zip; \
			;; \
		Darwin) \
			if command -v brew >/dev/null 2>&1; then \
				brew update && (brew upgrade sonar-scanner || brew install sonar-scanner); \
			else \
				echo "Install Homebrew first, then: brew install sonar-scanner"; exit 1; \
			fi; \
			;; \
		*) \
			echo "Please update sonar-scanner manually for this OS."; \
			;; \
	esac
	@echo ""
	@sonar-scanner --version 2>/dev/null | head -3 || echo "Run 'sonar-scanner --version' to verify."
	@echo "[OK] SonarQube update complete"

# Format Python code (helper target)
format-python: $(VENV_ACTIVATE) clean-whitespace
	@echo "Formatting Python code..."
	@$(PYTHON) -m black backend/ tests/

# Alias so the pre-commit hook's advice (`make format`) resolves to the
# black-formatting target.  The hook prints "Fix locally with: make format".
.PHONY: format
format: format-python

# MITRE "Lucky 13" (Christey 2007, "Unforgivable Vulnerabilities"): the
# thirteen classes found in five minutes.  Also run by test-python (they live
# in tests/) and by CI as a named step.  See tests/lucky13/conftest.py.
test-lucky13: $(VENV_ACTIVATE)
	@echo "=== MITRE 'Lucky 13' unforgivable vulnerabilities ==="
ifeq ($(OS),Windows_NT)
	@set OTEL_ENABLED=false && $(PYTHON) -m pytest tests/lucky13 -m lucky13 -q --tb=short -p no:cacheprovider
else
	@OTEL_ENABLED=false $(PYTHON) -m pytest tests/lucky13 -m lucky13 -q --tb=short -p no:cacheprovider
endif

# The security regression suite (ROADMAP 28.7): one test per fixed security
# finding, kept forever, listed in tests/security_regression/findings/*.yaml
# (finding, date, tests).  CI runs these tests once, in the normal suite; the
# index gate (tests/security_regression/test_security_regression_index.py)
# fails when a listed test is deleted or renamed.  This runs the suite alone.
# Each test tree on its own (a shared basename collides); exit 5 is "none
# selected in this tree".
.PHONY: test-security-regression fuzz
test-security-regression: $(VENV_ACTIVATE)
	@echo "=== Security regression suite ==="
	@OTEL_ENABLED=false $(PYTHON) -m pytest tests -m security_regression -q --tb=short -p no:cacheprovider
	@OTEL_ENABLED=false $(PYTHON) -m pytest backend/tests -m security_regression -q --tb=short -p no:cacheprovider || [ $$? -eq 5 ]

# ROADMAP 28.7: the fuzz tests (tests/fuzz: the agent message door, the size
# bounds, the parsers of agent-supplied JSON, validators of values that reach
# a command line) run in every `make test` and CI with a small, fixed example
# count; this runs them with the large random "fuzz" hypothesis profile.
# FUZZ_EXAMPLES overrides the example count.
fuzz: $(VENV_ACTIVATE)
	@echo "=== Deep fuzz: agent message door, parsers and validators (hypothesis 'fuzz' profile) ==="
	@HYPOTHESIS_PROFILE=fuzz OTEL_ENABLED=false $(if $(FUZZ_EXAMPLES),FUZZ_EXAMPLES=$(FUZZ_EXAMPLES)) $(PYTHON) -m pytest tests/fuzz -q --tb=short -p no:cacheprovider -n auto

# Secrets in logs (ROADMAP 28.5).  scan-test-logs runs both test trees with
# every log record (DEBUG, the backend included) captured under
# build/test-logs -- on disk, never /tmp -- then scans them for seeded test
# secrets and secret-shaped strings (scripts/scan_logs_for_secrets.py).
# Test failures do not stop the scan; the scan's own result is the gate.
# scan-logs scans logs captured some other way: make scan-logs LOGS=<dir>.
# Neither calls git.
LOG_SCAN_DIR ?= build/test-logs
scan-test-logs: $(VENV_ACTIVATE)
	@echo "=== Test run with every log record captured ($(LOG_SCAN_DIR)) ==="
	@rm -rf $(LOG_SCAN_DIR) && mkdir -p $(LOG_SCAN_DIR)
	-@SYSMANAGE_LOG_SCAN=1 $(PYTHON) -m pytest tests/ --ignore=tests/ui -n 2 -q -o addopts="" -p no:cacheprovider --log-file=$(LOG_SCAN_DIR)/tests.log --log-file-level=DEBUG
	-@SYSMANAGE_LOG_SCAN=1 $(PYTHON) -m pytest backend/tests/ -n 2 -q -o addopts="" -p no:cacheprovider --log-file=$(LOG_SCAN_DIR)/backend-tests.log --log-file-level=DEBUG
	@$(MAKE) --no-print-directory scan-logs LOGS=$(LOG_SCAN_DIR)

scan-logs: $(VENV_ACTIVATE)
	@echo "=== Secrets in logs ($(or $(LOGS),$(LOG_SCAN_DIR))) ==="
	@$(PYTHON) scripts/scan_logs_for_secrets.py $(or $(LOGS),$(LOG_SCAN_DIR))

# Python tests
test-python: $(VENV_ACTIVATE) clean-whitespace
	@echo "=== Running Python Tests ==="
	@echo "Cleaning old SQLite test databases..."
ifeq ($(OS),Windows_NT)
	-@del /s /q *.db >nul 2>&1
	-@del /q "%TEMP%\*sysmanage*.db" >nul 2>&1
	-@del /q "%TEMP%\tmp*.db" >nul 2>&1
else
	@# Surgical, no filesystem walk: test DBs are either in-memory (sqlite://)
	@# or tempfile.mkstemp() files in $$TMPDIR.  The only on-disk repo DB is a
	@# stray ./<name>.db written to cwd when the app boots with a file-sqlite
	@# config (db.py: sqlite:///<db_name>) -- always top-level, never nested.
	@# A recursive ``find .`` here just crawled the tree (brutal on NFS) to
	@# delete nothing, so target the real locations directly.
	-@rm -f ./*.db ./tests/*.db 2>/dev/null || true
	-@rm -f "$${TMPDIR:-/tmp}"/*sysmanage*.db "$${TMPDIR:-/tmp}"/tmp*.db 2>/dev/null || true
	-@rm -f /tmp/*sysmanage*.db /tmp/tmp*.db 2>/dev/null || true
endif
# Backend tests run as TWO separate pytest processes accumulating into
# one coverage dataset via --cov-append: tests/ (canonical) then
# backend/tests/ (a second tree CI used to skip -- proplus/federation/
# management-API suites).  They CANNOT share one -n auto run (cross-tree
# xdist worker crashes).  The --cov-fail-under ratchet on the final run
# gates the COMBINED total so coverage can't silently decline; bump it
# when the real number rises.
# tests/ui/ is EXCLUDED here on purpose: it is the Selenium browser suite, and it
# only runs on the BSDs, via `make test-ui`, because Playwright ships no BSD
# build. Everywhere else `make test-e2e` (Playwright) is the browser coverage.
# Without this note the bare --ignore reads like neglect -- it was misread that
# way on 2026-08-13 and nearly deleted, which would have left OpenBSD, FreeBSD
# and NetBSD with no browser tests at all.
ifeq ($(OS),Windows_NT)
	@set OTEL_ENABLED=false && $(PYTHON) -m pytest tests/ --ignore=tests/ui/ -v --tb=short -n auto --dist=loadfile --cov=backend --cov-report=
	@set OTEL_ENABLED=false && $(PYTHON) -m pytest backend/tests/ -v --tb=short -n auto --dist=loadfile --cov=backend --cov-append --cov-report=term-missing --cov-report=html --cov-report=xml --cov-fail-under=83
else
	@OTEL_ENABLED=false $(PYTHON) -m pytest tests/ --ignore=tests/ui/ -v --tb=short -n auto --dist=loadfile --cov=backend --cov-report=
	@OTEL_ENABLED=false $(PYTHON) -m pytest backend/tests/ -v --tb=short -n auto --dist=loadfile --cov=backend --cov-append --cov-report=term-missing --cov-report=html --cov-report=xml --cov-fail-under=83
endif
	@echo "[OK] Python tests completed"

# TypeScript/React tests
test-typescript:
	@echo "=== Running TypeScript/React Tests ==="
	@cd frontend && npm run test:coverage
	@echo "[OK] TypeScript tests completed"

# UI integration tests (Selenium fallback for BSD systems where Playwright isn't available)
# On non-BSD systems, use 'make test-e2e' instead for the TypeScript Playwright tests
test-ui: $(VENV_ACTIVATE)
ifeq ($(OS),Windows_NT)
	@echo "[SKIP] Use 'make test-e2e' for Playwright E2E tests on Windows"
else
	@if [ "$(shell uname -s)" = "NetBSD" ]; then \
		echo "=== Running UI Integration Tests (Selenium) ==="; \
		echo "[SKIP] Browser automation is not runnable on NetBSD: both Chromium and Firefox crash in headless mode."; \
		echo "       Same treatment as Playwright and artillery above -- a platform that cannot run the tool, not a product failure."; \
	elif [ "$(shell uname -s)" = "OpenBSD" ] || [ "$(shell uname -s)" = "FreeBSD" ]; then \
		echo "=== Running UI Integration Tests (Selenium) ==="; \
		echo "[INFO] Using Selenium fallback on BSD systems (OpenBSD/FreeBSD)"; \
		OTEL_ENABLED=false PYTHONPATH=tests/ui:$$PYTHONPATH $(PYTHON) -m pytest tests/ui/test_login_selenium.py tests/ui/test_hosts_selenium.py tests/ui/test_updates_selenium.py --confcutdir=tests/ui -p tests.ui.conftest_selenium -v --tb=short || { echo "[FAIL] Selenium UI integration tests failed"; exit 1; }; \
		echo "[OK] Selenium UI integration tests completed"; \
	else \
		echo "[SKIP] Use 'make test-e2e' for Playwright E2E tests on $(shell uname -s)"; \
	fi
endif

# Playwright tests only (deprecated - use test-e2e instead)
test-playwright:
	@echo "[DEPRECATED] 'make test-playwright' is deprecated. Use 'make test-e2e' instead."
	@$(MAKE) test-e2e

# Performance testing with Artillery (browser performance tests are now in test-e2e via performance.spec.ts)
#
# NOTE: the Unix recipe below is a single backslash-continued logical line. Do NOT add
# indented `#` shell comments inside it: some shells collapse the backslash-newlines
# before comment recognition, so a mid-recipe `#` swallows the rest of the line
# (trap, fi, closing quotes) and make dies with "syntax error: unexpected end of file".
# Two such things the recipe relies on, documented here where it's safe:
#   - The `trap ... EXIT` deletes the perf-test user and stops any backend we started,
#     even if artillery or the report checks fail partway through the recipe.
#   - The report sanity-check treats a run with zero 2xx responses as a failure
#     (endpoints 404, auth 401, or a misconfigured server all produce traffic-but-no-success).
test-performance: $(VENV_ACTIVATE)
	@echo "=== Running Performance Tests (Artillery) ==="
ifeq ($(OS),Windows_NT)
	@echo "[INFO] Running Artillery load tests for backend API..."
	@where artillery >nul 2>nul || ( \
		echo "[ERROR] Artillery not found. Installing..." && \
		npm install -g artillery@latest \
	)
	@$(PYTHON) scripts/generate_artillery_config.py
	@echo "[INFO] Running Artillery load tests (target read from artillery.yml)"
	@echo "[NOTE] Ensure the SysManage backend is running and reachable on the configured port"
	@artillery run artillery.yml --output artillery-report.json
	@if exist artillery-report.json ( \
		artillery report artillery-report.json --output artillery-report.html && \
		echo "[INFO] Artillery report generated: artillery-report.html" \
	)
	@echo "[INFO] Running performance regression analysis..."
	@$(PYTHON) scripts/performance_regression_check.py
else
	@set -e; \
	if [ "$(shell uname -s)" = "OpenBSD" ] || [ "$(shell uname -s)" = "FreeBSD" ] || [ "$(shell uname -s)" = "NetBSD" ]; then \
		echo "[SKIP] Artillery not supported on $(shell uname -s) - performance tests skipped"; \
	else \
		if ! command -v npm >/dev/null 2>&1; then \
			echo "[ERROR] npm not found. Please install Node.js and npm first."; \
			exit 1; \
		fi; \
		echo "[INFO] Running Artillery load tests for backend API..."; \
		echo "[INFO] (Artillery is fetched on demand via npx -- first run downloads to ~/.npm/_npx cache, no global install or sudo required)"; \
		echo "[INFO] Regenerating artillery.yml from sysmanage.yaml to pick up the current api.port..."; \
		$(PYTHON) scripts/generate_artillery_config.py; \
		TARGET_URL=$$($(PYTHON) -c "import yaml; print(yaml.safe_load(open('artillery.yml'))['config']['target'])"); \
		echo "[INFO] Artillery target: $$TARGET_URL"; \
		echo "[INFO] Pre-flight: checking that the SysManage backend is reachable at $$TARGET_URL/api/health..."; \
		BACKEND_STARTED_BY_US=0; \
		if ! curl --silent --fail --max-time 5 --output /dev/null "$$TARGET_URL/api/health"; then \
			echo "[INFO] Backend not running - starting one in the background for the load test."; \
			mkdir -p logs; \
			. $(VENV_ACTIVATE) && SYSMANAGE_DISABLE_EMAIL=true nohup $(PYTHON) -m backend.main > logs/backend-perf.log 2>&1 & \
			PERF_BACKEND_PID=$$!; \
			echo "$$PERF_BACKEND_PID" > logs/backend-perf.pid; \
			BACKEND_STARTED_BY_US=1; \
			echo "[INFO] Backend PID: $$PERF_BACKEND_PID - waiting up to 180s for /api/health..."; \
			BACKEND_READY=0; \
			for i in $$(seq 1 90); do \
				if curl --silent --fail --max-time 2 --output /dev/null "$$TARGET_URL/api/health"; then \
					BACKEND_READY=1; \
					echo "[INFO] Backend is ready."; \
					break; \
				fi; \
				sleep 2; \
			done; \
			if [ $$BACKEND_READY -eq 0 ]; then \
				echo "[ERROR] Backend failed to become healthy within 180s. See logs/backend-perf.log."; \
				kill $$PERF_BACKEND_PID 2>/dev/null || true; \
				rm -f logs/backend-perf.pid; \
				exit 1; \
			fi; \
		else \
			echo "[INFO] Backend already running - using it."; \
		fi; \
		echo "[INFO] Pre-warming backend (10 health pings) so cold-start outliers do not skew p99..."; \
		for i in 1 2 3 4 5 6 7 8 9 10; do \
			curl --silent --fail --max-time 5 --output /dev/null "$$TARGET_URL/api/health" || true; \
		done; \
		echo "[INFO] Provisioning perf-test user (e2e-test@sysmanage.org)..."; \
		. $(VENV_ACTIVATE) && $(PYTHON) scripts/e2e_test_user.py create; \
		trap ' \
			. $(VENV_ACTIVATE) && $(PYTHON) scripts/e2e_test_user.py delete >/dev/null 2>&1 || true; \
			if [ "$$BACKEND_STARTED_BY_US" = "1" ] && [ -f logs/backend-perf.pid ]; then \
				echo "[INFO] Stopping perf-test backend (PID $$(cat logs/backend-perf.pid))..."; \
				kill $$(cat logs/backend-perf.pid) 2>/dev/null || true; \
				lsof -ti:8080 | xargs kill -9 2>/dev/null || true; \
				rm -f logs/backend-perf.pid; \
			fi \
		' EXIT; \
		echo "[INFO] Running Artillery load tests against $$TARGET_URL..."; \
		npx --yes artillery@latest run artillery.yml --output artillery-report.json; \
		if [ ! -f artillery-report.json ]; then \
			echo "[ERROR] Artillery did not produce a report (run failed silently?)"; \
			exit 1; \
		fi; \
		REPORT_SUMMARY=$$($(PYTHON) -c "import json,sys; d=json.load(open('artillery-report.json')); c=d.get('aggregate',{}).get('counters',{}); created=c.get('vusers.created',0); failed=c.get('vusers.failed',0); responses=c.get('http.responses',0); ok_2xx=sum(v for k,v in c.items() if k.startswith('http.codes.2')); err_4xx=sum(v for k,v in c.items() if k.startswith('http.codes.4')); err_5xx=sum(v for k,v in c.items() if k.startswith('http.codes.5')); print(f'{created}|{failed}|{responses}|{ok_2xx}|{err_4xx}|{err_5xx}')"); \
		CREATED=$$(echo "$$REPORT_SUMMARY" | cut -d'|' -f1); \
		FAILED=$$(echo "$$REPORT_SUMMARY"  | cut -d'|' -f2); \
		RESPONSES=$$(echo "$$REPORT_SUMMARY" | cut -d'|' -f3); \
		OK_2XX=$$(echo "$$REPORT_SUMMARY"   | cut -d'|' -f4); \
		ERR_4XX=$$(echo "$$REPORT_SUMMARY"  | cut -d'|' -f5); \
		ERR_5XX=$$(echo "$$REPORT_SUMMARY"  | cut -d'|' -f6); \
		echo "[INFO] Result summary: created=$$CREATED failed=$$FAILED responses=$$RESPONSES 2xx=$$OK_2XX 4xx=$$ERR_4XX 5xx=$$ERR_5XX"; \
		if [ "$$CREATED" -gt 0 ] && [ "$$FAILED" = "$$CREATED" ]; then \
			echo "[ERROR] All $$CREATED virtual users failed (likely connection errors)."; \
			exit 1; \
		fi; \
		if [ "$$RESPONSES" -gt 0 ] && [ "$$OK_2XX" = "0" ]; then \
			echo "[ERROR] $$RESPONSES HTTP responses received, but ZERO were 2xx (4xx=$$ERR_4XX, 5xx=$$ERR_5XX)."; \
			echo "[ERROR] The load test ran but every request was rejected by the server."; \
			echo "[ERROR] Likely causes: artillery.yml scenarios hit endpoints that don't exist (404),"; \
			echo "[ERROR] use auth credentials that don't work (401), or the server is misconfigured."; \
			echo "[ERROR] Inspect artillery-report.json or artillery-report.html for detail."; \
			exit 1; \
		fi; \
		npx --yes artillery@latest report artillery-report.json --output artillery-report.html; \
		echo "[INFO] Artillery report generated: artillery-report.html"; \
		echo "[INFO] Running performance regression analysis..."; \
		$(PYTHON) scripts/performance_regression_check.py; \
		echo "[OK] Performance tests completed successfully ($$CREATED virtual users, $$FAILED failed)"; \
	fi
endif
	@echo "[INFO] Browser performance tests are included in 'make test-e2e' (performance.spec.ts)"

# Vite tests only (alias for test-typescript)
test-vite: test-typescript

# Frontend E2E tests (Playwright TypeScript tests in frontend/e2e/)
# Linux/macOS: runs against an isolated throwaway stack (tests/ui/e2e_run.py on
# top of tests/ui/ui_stack.py + tests/load/stack.py) on its own ports, so the
# developer's server on 8080/3000 and its database are never touched.
# Windows: starts its own backend (8080) + frontend (3000) on a hermetic config.
test-e2e: $(VENV_ACTIVATE)
	@echo "=== Running Frontend E2E Tests (Playwright) ==="
ifeq ($(OS),Windows_NT)
	@if not exist logs mkdir logs
	@if exist logs\e2e-fail.flag del logs\e2e-fail.flag
	@echo "[INFO] Freeing ports 8080 and 3000 if a prior run left them in use..."
	-@powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8080,3000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $$_.OwningProcess -Force -ErrorAction SilentlyContinue }"
	@REM Hermetic config: copy the box's config but inject a throwaway jwt_secret and
	@REM disable vault, so the e2e backend never depends on the real OpenBAO (which would
	@REM make the test brittle) yet can still sign JWTs. Reuses the box's DB creds so the
	@REM e2e test user and the e2e backend share one database. Generated WITHOUT
	@REM SYSMANAGE_CONFIG_PATH set, so it reads the real config as its source.
	@echo "[INFO] Generating hermetic e2e config (inject jwt_secret, disable vault - real OpenBAO untouched)..."
	@$(PYTHON) scripts\make_e2e_config.py logs\e2e-config.yaml
	@echo "[INFO] Creating E2E test user (clearing any leftover first)..."
	-@set SYSMANAGE_MULTITENANCY=false && set SYSMANAGE_CONFIG_PATH=%CD%\logs\e2e-config.yaml && $(PYTHON) scripts\e2e_test_user.py delete
	@set SYSMANAGE_MULTITENANCY=false && set SYSMANAGE_CONFIG_PATH=%CD%\logs\e2e-config.yaml && $(PYTHON) scripts\e2e_test_user.py create
	@echo "[INFO] Starting backend API server (email disabled, single-tenant, hermetic config)..."
	@REM < NUL detaches the child's stdin so it can't grab the console (vite/uvicorn
	@REM otherwise hold the terminal in raw mode and eat keystrokes if teardown misses them).
	@start /B cmd /c "set SYSMANAGE_DISABLE_EMAIL=true && set SYSMANAGE_MULTITENANCY=false && set SYSMANAGE_CONFIG_PATH=%CD%\logs\e2e-config.yaml && $(PYTHON) -m backend.main < NUL > logs\backend-e2e.log 2>&1"
	@echo "[INFO] Waiting for backend to be ready on port 8080 (up to 180s)..."
	-@powershell -NoProfile -Command "$$ok=$$false; for ($$i=1; $$i -le 90; $$i++) { try { Invoke-WebRequest -Uri http://127.0.0.1:8080/api/health -TimeoutSec 2 -UseBasicParsing | Out-Null; Write-Host '[INFO] Backend is ready!'; $$ok=$$true; break } catch { Write-Host ('[INFO] Waiting for backend... (' + $$i + '/90)'); Start-Sleep -Seconds 2 } }; if (-not $$ok) { Write-Host '[WARN] Backend not healthy within 180s - tests may fail; see logs\backend-e2e.log' }"
	@echo "[INFO] Starting frontend dev server on port 3000..."
	@REM NOTE: do NOT set VITE_HOST=127.0.0.1 here - on Windows/ARM64 Node resolves the
	@REM literal IP via getaddrinfo and vite dies with 'ENOTFOUND 127.0.0.1'. Default bind works.
	@cd frontend && start /B cmd /c "set VITE_PORT=3000 && set FORCE_HTTP=true && npm start < NUL > ..\logs\frontend-e2e.log 2>&1"
	@echo "[INFO] Waiting for frontend to be ready on port 3000 (up to 120s; vite cold-starts + re-optimizes deps)..."
	-@powershell -NoProfile -Command "for ($$i=1; $$i -le 60; $$i++) { try { Invoke-WebRequest -Uri http://localhost:3000 -TimeoutSec 2 -UseBasicParsing | Out-Null; Write-Host '[INFO] Frontend ready!'; break } catch { Write-Host ('[INFO] Waiting for frontend... (' + $$i + '/60)'); Start-Sleep -Seconds 2 } }"
	@echo "[INFO] Running E2E tests..."
	-@cd frontend && set PLAYWRIGHT_BASE_URL=http://localhost:3000 && (npm run test:e2e || echo FAIL > ..\logs\e2e-fail.flag)
	@echo "[INFO] Stopping servers (freeing ports 8080 and 3000)..."
	@REM Kill by listening port (reliable) - 'start /B' processes have no window title,
	@REM so the old 'taskkill /FI WINDOWTITLE eq *vite*' never matched and they leaked.
	-@powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8080,3000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $$_.OwningProcess -Force -ErrorAction SilentlyContinue }"
	@echo "[INFO] Cleaning up E2E test user..."
	-@set SYSMANAGE_MULTITENANCY=false && set SYSMANAGE_CONFIG_PATH=%CD%\logs\e2e-config.yaml && $(PYTHON) scripts\e2e_test_user.py delete
	@if exist logs\e2e-fail.flag (del logs\e2e-fail.flag & echo [ERROR] E2E tests failed. & exit /b 1)
	@echo "[OK] E2E tests passed."
else
	@if [ "$(shell uname -s)" = "OpenBSD" ] || [ "$(shell uname -s)" = "FreeBSD" ] || [ "$(shell uname -s)" = "NetBSD" ]; then \
		echo "[SKIP] Playwright E2E tests not supported on $(shell uname -s)"; \
	else \
		mkdir -p logs; \
		echo "[INFO] Building frontend bundle for E2E (vite build)..."; \
		echo "[INFO] (E2E serves the bundled build via vite preview, not the dev server: the dev server transforms modules on the fly via esbuild, whose service deadlocks under concurrent Playwright-worker load and hangs page.goto(/login). The prebuilt bundle has no on-the-fly transforms; mirrors CI - see the preview block in frontend/vite.config.ts.)"; \
		(cd frontend && NODE_ENV=production npm run build > ../logs/frontend-e2e-build.log 2>&1) || { echo "[ERROR] Frontend build failed - see logs/frontend-e2e-build.log"; exit 1; }; \
		echo "[INFO] Running E2E tests against an isolated throwaway stack (tests/ui/e2e_run.py):"; \
		echo "[INFO]   its own PostgreSQL, a config written from scratch (never /etc/sysmanage.yaml),"; \
		echo "[INFO]   its own ports on 127.0.0.1. Nothing on 8080/3000 is touched; the database is"; \
		echo "[INFO]   dropped afterwards. Server log: .runtime-logs/load-41/server.log"; \
		. $(VENV_ACTIVATE) && OTEL_ENABLED=false $(PYTHON) -m tests.ui.e2e_run --cwd frontend -- npm run test:e2e || { \
			E2E_EXIT=$$?; \
			echo "[ERROR] E2E tests failed with exit code $$E2E_EXIT"; \
			exit $$E2E_EXIT; \
		}; \
	fi
endif
	@echo "[OK] Frontend E2E tests completed"

# Model synchronization check
check-test-models:
	@echo "=== Checking Test Model Synchronization ==="
	@$(PYTHON) scripts/check_test_models.py

# Combined testing
# Note: test-ui only runs on BSD systems (Selenium fallback). On other platforms, test-e2e handles UI tests.
# test-ui self-skips off the BSDs and test-e2e self-skips ON them, so both
# belong in the chain: whichever browser suite the platform can actually run
# is the one that runs. Before this, `make test` on a BSD ran NO browser
# tests -- test-e2e skipped and nothing invoked the Selenium fallback.
test: test-python test-typescript test-e2e test-ui test-performance
	@echo "[OK] All tests completed successfully!"

# Build frontend for production
build:
	@echo "=== Building Frontend ==="
	@echo "Installing Node.js dependencies..."
	@cd frontend && npm ci --legacy-peer-deps
	@echo "Building React frontend with Vite..."
	@cd frontend && npm run build
	@echo "[OK] Frontend build completed - output in frontend/dist/"

# Clean artifacts
clean:
	@echo "Cleaning test artifacts and cache..."
ifeq ($(OS),Windows_NT)
	-@del /s /q *.pyc >nul 2>&1
	-@rmdir /s /q __pycache__ >nul 2>&1
	-@rmdir /s /q .pytest_cache >nul 2>&1
	-@rmdir /s /q htmlcov >nul 2>&1
	-@del /q .coverage >nul 2>&1
	-@rmdir /s /q frontend\coverage >nul 2>&1
	-@rmdir /s /q frontend\dist >nul 2>&1
else
	@find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -delete 2>/dev/null || true
	@rm -rf htmlcov/ .coverage
	@cd frontend && rm -rf coverage/ dist/ 2>/dev/null || true
	# Packaging staging scratch: build-temp holds a STALE copy of
	# requirements.txt (build-temp/sysmanage-<ver>/) that an authenticated
	# `safety scan` double-reports against pre-fix pins. Remove the scratch
	# only -- NOT installer/dist itself, which holds built release artifacts.
	@rm -rf installer/dist/build-temp/ 2>/dev/null || true
endif
	@echo "[OK] Clean completed"

# Server management targets with shell detection
start:
	@echo "Stopping any existing processes..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/stop.ps1 2>nul || echo "No processes to stop"
else
	@./scripts/stop.sh 2>/dev/null || echo "No processes to stop"
endif
	@echo ""
	@echo "Starting OpenBAO development server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/start-openbao-nohup.ps1
else
	@./scripts/start-openbao.sh
endif
	@echo ""
	@echo "Starting telemetry services..."
	@$(MAKE) start-telemetry
	@echo ""
	@echo "Starting SysManage server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/start-nohup.ps1
else
	@if [ -n "$$ZSH_VERSION" ]; then \
		echo "Detected zsh shell, using start.sh"; \
		./scripts/start.sh; \
	elif [ -n "$$BASH_VERSION" ]; then \
		echo "Detected bash shell, using start.sh"; \
		./scripts/start.sh; \
	elif [ -n "$$KSH_VERSION" ]; then \
		echo "Detected ksh shell, using start.sh"; \
		./scripts/start.sh; \
	else \
		echo "Detected POSIX shell, using start.sh"; \
		./scripts/start.sh; \
	fi
endif

stop:
	@echo "Stopping SysManage server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/stop.ps1 || scripts\stop.cmd
else
	@if [ -n "$$ZSH_VERSION" ]; then \
		echo "Detected zsh shell, using stop.sh"; \
		./scripts/stop.sh; \
	elif [ -n "$$BASH_VERSION" ]; then \
		echo "Detected bash shell, using stop.sh"; \
		./scripts/stop.sh; \
	elif [ -n "$$KSH_VERSION" ]; then \
		echo "Detected ksh shell, using stop.sh"; \
		./scripts/stop.sh; \
	else \
		echo "Detected POSIX shell, using stop.sh"; \
		./scripts/stop.sh; \
	fi
endif
	@echo ""
	@echo "Stopping telemetry services..."
	@$(MAKE) stop-telemetry
	@echo ""
	@echo "Stopping OpenBAO development server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/stop-openbao.ps1 || scripts\stop-openbao.cmd
else
	@./scripts/stop-openbao.sh
endif

# OpenBAO (Vault) management targets
start-openbao:
	@echo "Starting OpenBAO development server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/start-openbao.ps1 || scripts\start-openbao.cmd
else
	@./scripts/start-openbao.sh
endif

stop-openbao:
	@echo "Stopping OpenBAO development server..."
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/stop-openbao.ps1 || scripts\stop-openbao.cmd
else
	@./scripts/stop-openbao.sh
endif

status-openbao:
ifeq ($(OS),Windows_NT)
	@powershell -ExecutionPolicy Bypass -File scripts/status-openbao.ps1 || scripts\status-openbao.cmd
else
	@./scripts/status-openbao.sh
endif

# Development server targets (legacy compatibility)
run-dev: start
	@echo "Legacy run-dev target - use 'make start' instead"

stop-dev: stop
	@echo "Legacy stop-dev target - use 'make stop' instead"

# Telemetry management targets (installation happens in install-dev)
start-telemetry:
	@echo "Starting telemetry services..."
ifeq ($(OS),Windows_NT)
	@echo "Starting OpenTelemetry Collector..."
	-@powershell -Command "if (Test-Path '$(USERPROFILE)\AppData\Local\bin\otelcol-contrib.exe') { Start-Process -FilePath '$(USERPROFILE)\AppData\Local\bin\otelcol-contrib.exe' -ArgumentList '--config=config/otel-collector-config.yml' -WindowStyle Minimized -PassThru | ForEach-Object { $$_.Id | Out-File -FilePath 'logs/otel-collector.pid' -Encoding ASCII } } else { Write-Host '[WARNING] otelcol-contrib.exe not found. Run make install-dev first.' }; exit 0"
	@echo "Starting Prometheus..."
	-@powershell -Command "if (-not (Test-Path 'data/prometheus')) { New-Item -ItemType Directory -Path 'data/prometheus' -Force | Out-Null }; Remove-Item 'data/prometheus/queries.active' -ErrorAction SilentlyContinue; exit 0"
	-@powershell -Command "if (Test-Path '$(USERPROFILE)\AppData\Local\bin\prometheus.exe') { Start-Process -FilePath '$(USERPROFILE)\AppData\Local\bin\prometheus.exe' -ArgumentList '--config.file=config/prometheus.yml','--web.listen-address=:9091','--storage.tsdb.path=data/prometheus' -WindowStyle Minimized -PassThru | ForEach-Object { $$_.Id | Out-File -FilePath 'logs/prometheus.pid' -Encoding ASCII } } else { Write-Host '[WARNING] prometheus.exe not found. Run make install-dev first.' }; exit 0"
else
	@echo "Starting OpenTelemetry Collector..."
	@if command -v otelcol-contrib >/dev/null 2>&1; then \
		OTEL_CONFIG="config/otel-collector-config.yml"; \
		if [ "$$(uname -s)" = "OpenBSD" ] && [ -f "config/otel-collector-config-openbsd.yml" ]; then \
			OTEL_CONFIG="config/otel-collector-config-openbsd.yml"; \
			echo "Using OpenBSD-specific OTel config"; \
		elif [ "$$(uname -s)" = "NetBSD" ] && [ -f "config/otel-collector-config-netbsd.yml" ]; then \
			OTEL_CONFIG="config/otel-collector-config-netbsd.yml"; \
			echo "Using NetBSD-specific OTel config"; \
		fi; \
		nohup otelcol-contrib --config=$$OTEL_CONFIG > logs/otel-collector.log 2>&1 & echo $$! > logs/otel-collector.pid; \
		echo "OpenTelemetry Collector started (PID: $$(cat logs/otel-collector.pid))"; \
	else \
		echo "[WARNING] otelcol-contrib not found. Run 'make install-dev' first."; \
	fi
	@echo "Starting Prometheus..."
	@PROMETHEUS_BIN=""; \
	if [ -f "$$HOME/.local/bin/prometheus" ]; then \
		PROMETHEUS_BIN="$$HOME/.local/bin/prometheus"; \
	elif command -v prometheus >/dev/null 2>&1; then \
		PROMETHEUS_BIN="prometheus"; \
	fi; \
	if [ -n "$$PROMETHEUS_BIN" ]; then \
		if [ ! -d "data/prometheus" ]; then \
			if [ "$$(uname -s)" = "OpenBSD" ]; then \
				doas mkdir -p data/prometheus && doas chown -R $(USER):$(USER) data/prometheus; \
			else \
				mkdir -p data/prometheus; \
			fi; \
		fi; \
		nohup $$PROMETHEUS_BIN --config.file=config/prometheus.yml --web.listen-address=:9091 --storage.tsdb.path=./data/prometheus --storage.tsdb.retention.time=15d --storage.tsdb.retention.size=10GB > logs/prometheus.log 2>&1 & echo $$! > logs/prometheus.pid; \
		echo "Prometheus started (PID: $$(cat logs/prometheus.pid))"; \
	else \
		echo "[WARNING] prometheus not found. Run 'make install-dev' first."; \
	fi
endif
	@echo ""
	@echo "[OK] Telemetry services started successfully"
	@echo "  - OpenTelemetry Collector: http://localhost:4317 (gRPC), http://localhost:4318 (HTTP)"
	@echo "  - OpenTelemetry Collector UI: http://localhost:55679"
	@echo "  - Prometheus: http://localhost:9091"
	@echo "  - Prometheus metrics scraper: http://localhost:9090 (from SysManage backend)"
	@echo ""
	@echo "Note: the server's OpenTelemetry export is OFF by default. To send it to this"
	@echo "      collector, start the server with OTEL_ENABLED=true and"
	@echo "      OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317 (or set telemetry: in sysmanage.yaml)."

stop-telemetry:
	@echo "Stopping telemetry services..."
ifeq ($(OS),Windows_NT)
	@powershell -Command "Get-Process otelcol-contrib -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue" 2>nul || exit 0
	@if exist logs\otel-collector.pid del logs\otel-collector.pid 2>nul
	@powershell -Command "Get-Process prometheus -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue" 2>nul || exit 0
	@if exist logs\prometheus.pid del logs\prometheus.pid 2>nul
else
	@if [ -f logs/otel-collector.pid ]; then \
		kill $$(cat logs/otel-collector.pid) 2>/dev/null || true; \
		rm -f logs/otel-collector.pid; \
		echo "OpenTelemetry Collector stopped"; \
	fi
	@if [ -f logs/prometheus.pid ]; then \
		kill $$(cat logs/prometheus.pid) 2>/dev/null || true; \
		rm -f logs/prometheus.pid; \
		echo "Prometheus stopped"; \
	fi
endif
	@echo "[OK] Telemetry services stopped"

status-telemetry:
	@echo "=== Telemetry Services Status ==="
ifeq ($(OS),Windows_NT)
	@if exist logs\otel-collector.pid (powershell -Command "Get-Process -Id (Get-Content logs\otel-collector.pid) -ErrorAction SilentlyContinue" && echo "OpenTelemetry Collector: RUNNING") else (echo "OpenTelemetry Collector: STOPPED")
	@if exist logs\prometheus.pid (powershell -Command "Get-Process -Id (Get-Content logs\prometheus.pid) -ErrorAction SilentlyContinue" && echo "Prometheus: RUNNING") else (echo "Prometheus: STOPPED")
else
	@if [ -f logs/otel-collector.pid ]; then \
		if ps -p $$(cat logs/otel-collector.pid) > /dev/null 2>&1; then \
			echo "OpenTelemetry Collector: RUNNING (PID: $$(cat logs/otel-collector.pid))"; \
		else \
			echo "OpenTelemetry Collector: STOPPED (stale PID file)"; \
			rm -f logs/otel-collector.pid; \
		fi; \
	else \
		echo "OpenTelemetry Collector: STOPPED"; \
	fi
	@if [ -f logs/prometheus.pid ]; then \
		if ps -p $$(cat logs/prometheus.pid) > /dev/null 2>&1; then \
			echo "Prometheus: RUNNING (PID: $$(cat logs/prometheus.pid))"; \
		else \
			echo "Prometheus: STOPPED (stale PID file)"; \
			rm -f logs/prometheus.pid; \
		fi; \
	else \
		echo "Prometheus: STOPPED"; \
	fi
endif
	@echo ""
	@echo "Service URLs:"
	@echo "  - OpenTelemetry Collector gRPC: http://localhost:4317"
	@echo "  - OpenTelemetry Collector HTTP: http://localhost:4318"
	@echo "  - OpenTelemetry Collector UI: http://localhost:55679"
	@echo "  - Prometheus: http://localhost:9091"

# OpenBSD grpcio: OpenBSD 8.0 packages it (py3-grpcio); 7.9 does not.  Where
# the package exists it is used -- scripts/link-openbsd-package.sh installs it
# and links only its own files into the venv, so pip sees grpcio as
# satisfied.  Elsewhere the patched source build below runs (5-10 minutes).
build-grpcio-openbsd: $(VENV_ACTIVATE)
	@if pkg_info -Q py3-grpcio 2>/dev/null | grep -q '^py3-grpcio-[0-9]' || pkg_info -e 'py3-grpcio-*' >/dev/null 2>&1; then \
		echo "[INFO] This OpenBSD release packages grpcio (py3-grpcio) - using it instead of building from source"; \
		sh scripts/link-openbsd-package.sh $(PYTHON) py3-grpcio || exit 1; \
		$(PYTHON) -c 'import grpc; print("[OK] grpcio", grpc.__version__, "from the OpenBSD package")'; \
	else \
		$(MAKE) --no-print-directory build-grpcio-openbsd-source; \
	fi

# The patched grpcio source build (OpenBSD releases without py3-grpcio).
build-grpcio-openbsd-source: $(VENV_ACTIVATE)
	@echo "=== Building grpcio for OpenBSD ==="
	@echo "[INFO] Uninstalling any existing grpcio..."
	@$(PYTHON) -m pip uninstall -y grpcio 2>/dev/null || true
	@mkdir -p $$HOME/tmp
	@export TMPDIR=$$HOME/tmp && \
	PYTHON_PATH=$$(cd $(CURDIR) && pwd)/$(PYTHON) && \
	echo "[INFO] Downloading grpcio source for patching..." && \
	$$PYTHON_PATH -m pip download --no-binary=grpcio --no-deps grpcio==1.71.0 -d $$HOME/tmp/ && \
	cd $$HOME/tmp && tar -xzf grpcio-1.71.0.tar.gz && \
	echo "[INFO] Applying OpenBSD patches from ports..." && \
	cd $$HOME/tmp/grpcio-1.71.0 && \
	PATCH_DIR=$$(cd $(CURDIR) && pwd)/patches/openbsd-grpc && \
	ABSEIL_PATCH=$$(cd $(CURDIR) && pwd)/patches/abseil-commonfields.patch && \
	ARES_PATCH=$$(cd $(CURDIR) && pwd)/patches/grpcio-ares-openbsd.patch && \
	patch -p0 < $$PATCH_DIR/patch-src_core_util_posix_directory_reader_cc && \
	patch -p1 < $$ABSEIL_PATCH && \
	patch -p1 < $$ARES_PATCH && \
	echo "[INFO] Configuring build to use bundled abseil (not system abseil)..." && \
	export CFLAGS="-isystem /usr/local/include" && \
	export CXXFLAGS="-std=c++17 -fpermissive -Wno-error -isystem /usr/local/include" && \
	export LDFLAGS="-L/usr/local/lib -Wl,-R/usr/local/lib" && \
	export GRPC_PYTHON_BUILD_SYSTEM_OPENSSL=1 && \
	export GRPC_PYTHON_BUILD_SYSTEM_ZLIB=1 && \
	export GRPC_PYTHON_BUILD_SYSTEM_CARES=1 && \
	export GRPC_PYTHON_BUILD_WITH_BORING_SSL_ASM="" && \
	export GRPC_PYTHON_DISABLE_LIBC_COMPATIBILITY=1 && \
	export GRPC_PYTHON_BUILD_EXT_COMPILER_JOBS=1 && \
	echo "[INFO] Building patched grpcio from source (this may take 5-10 minutes)..." && \
	$$PYTHON_PATH -m pip install --no-cache-dir --no-binary=:all: -v . 2>&1 | tee $$HOME/tmp/grpcio-build.log; \
	BUILD_RESULT=$$?; \
	if [ $$BUILD_RESULT -ne 0 ]; then \
		echo "[ERROR] grpcio build failed with exit code $$BUILD_RESULT"; \
		echo "[ERROR] Check log at $$HOME/tmp/grpcio-build.log"; \
		cd $(CURDIR) && rm -rf $$HOME/tmp/grpcio-1.71.0; \
		exit 1; \
	fi && \
	rm -rf $$HOME/tmp/grpcio-1.71.0* && \
	echo "[OK] grpcio 1.71.0 build completed successfully with OpenBSD patches"
# Installer targets
installer: build
	@echo "=== Auto-detecting platform for installer build ==="
ifeq ($(OS),Windows_NT)
	@echo "Windows detected - building .msi package"
	@$(MAKE) installer-msi
else
	@if [ "$$(uname -s)" = "Darwin" ]; then \
		echo "macOS detected - building .pkg package"; \
		$(MAKE) installer-macos; \
	elif [ "$$(uname -s)" = "OpenBSD" ]; then \
		echo "OpenBSD detected - building port tarball"; \
		$(MAKE) installer-openbsd; \
	elif [ "$$(uname -s)" = "FreeBSD" ]; then \
		echo "FreeBSD detected - building .pkg package"; \
		$(MAKE) installer-freebsd; \
	elif [ "$$(uname -s)" = "NetBSD" ]; then \
		echo "NetBSD detected - building .tgz package"; \
		$(MAKE) installer-netbsd; \
	elif [ -f /etc/os-release ]; then \
		. /etc/os-release; \
		if [ "$$ID" = "opensuse-leap" ] || [ "$$ID" = "opensuse-tumbleweed" ] || [ "$$ID" = "sles" ]; then \
			echo "openSUSE/SLES system detected - building RPM package"; \
			$(MAKE) installer-rpm-opensuse; \
		elif [ -f /etc/redhat-release ]; then \
			echo "Red Hat-based system detected - building RPM package"; \
			$(MAKE) installer-rpm-centos; \
		elif [ -f /etc/debian_version ] || [ -f /etc/lsb-release ]; then \
			echo "Debian-based system detected - building DEB package"; \
			$(MAKE) installer-deb; \
		else \
			echo "Unknown Linux distribution - cannot auto-detect installer type"; \
			exit 1; \
		fi; \
	else \
		echo "Unknown platform - cannot auto-detect installer type"; \
		exit 1; \
	fi
endif

# Packaging with a prebuilt web UI (ROADMAP 28.31).  The release builds
# frontend/dist and sbom/frontend-sbom.json ONCE (build-and-release.yml,
# build-frontend) and every packaging job runs with FRONTEND_PREBUILT=1:
# the installer targets below then check frontend/dist is there instead of
# running npm, and `make sbom` keeps the prebuilt frontend SBOM.  Unset (the
# local default), they build the frontend themselves, as before.
#   make installer-deb                      builds the frontend first
#   make installer-deb FRONTEND_PREBUILT=1  uses frontend/dist as it is
FRONTEND_PREBUILT ?=
# $(call frontend_build,<npm commands run inside frontend/>)
frontend_build = if [ "$(FRONTEND_PREBUILT)" = "1" ]; then \
		if [ ! -f frontend/dist/index.html ]; then \
			echo "ERROR: FRONTEND_PREBUILT=1 but frontend/dist/index.html is missing."; \
			echo "To fix it:"; \
			echo "  1. Put the release's release-frontend-build artifact in place (frontend/dist), or"; \
			echo "  2. Run the same make target without FRONTEND_PREBUILT=1 to build it here."; \
			exit 1; \
		fi; \
		echo "Using the prebuilt frontend in frontend/dist (FRONTEND_PREBUILT=1)"; \
	else \
		(cd frontend && $(1)) || exit 1; \
	fi

installer-deb:
	@echo "=== Building Ubuntu/Debian .deb Package ==="
	@echo ""
	@echo "Checking build dependencies..."
	@command -v dpkg-buildpackage >/dev/null 2>&1 || { \
		echo "ERROR: dpkg-buildpackage not found."; \
		echo "Install with: make install-dev"; \
		echo "Or manually: sudo apt-get install -y debhelper dh-python python3-all build-essential devscripts lintian nodejs npm"; \
		exit 1; \
	}
	@echo "✓ Build tools available"
	@echo ""
	@echo "Determining version..."
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Building version: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Building frontend..."; \
	$(call frontend_build,npm run build); \
	echo "✓ Frontend build complete"; \
	echo ""; \
	echo "Generating Software Bill of Materials (SBOM)..."; \
	$(MAKE) sbom; \
	echo ""; \
	echo "Creating build directory..."; \
	CURRENT_DIR=$$(pwd); \
	BUILD_TEMP="$$CURRENT_DIR/installer/dist/build-temp"; \
	BUILD_DIR="$$BUILD_TEMP/sysmanage-$$VERSION"; \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	mkdir -p "$$OUTPUT_DIR"; \
	rm -rf "$$BUILD_TEMP"; \
	mkdir -p "$$BUILD_DIR"; \
	echo "✓ Build directory created: $$BUILD_DIR"; \
	echo ""; \
	echo "Copying source files..."; \
	rsync -a --exclude='htmlcov' --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='node_modules' --exclude='.venv' backend/ "$$BUILD_DIR/backend/"; \
	mkdir -p "$$BUILD_DIR/frontend"; \
	rsync -a --exclude='node_modules' --exclude='coverage' frontend/dist/ "$$BUILD_DIR/frontend/dist/"; \
	rsync -a --exclude='node_modules' --exclude='coverage' frontend/public/ "$$BUILD_DIR/frontend/public/"; \
	cp requirements.txt "$$BUILD_DIR/"; \
	cp requirements-lock.txt "$$BUILD_DIR/"; \
	cp requirements-lock-pip.txt "$$BUILD_DIR/"; \
	cp alembic.ini "$$BUILD_DIR/"; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' alembic/ "$$BUILD_DIR/alembic/"; \
	cp -r config "$$BUILD_DIR/" 2>/dev/null || true; \
	cp -r scripts "$$BUILD_DIR/" 2>/dev/null || true; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' canary/ "$$BUILD_DIR/canary/"; \
	cp README.md "$$BUILD_DIR/" 2>/dev/null || touch "$$BUILD_DIR/README.md"; \
	mkdir -p "$$BUILD_DIR/sbom"; \
	cp sbom/*.json "$$BUILD_DIR/sbom/" 2>/dev/null || echo "Note: SBOM files not found, skipping"; \
	echo "✓ Application source copied"; \
	echo ""; \
	echo "Copying Debian packaging files..."; \
	cp -r installer/ubuntu/debian "$$BUILD_DIR/"; \
	mkdir -p "$$BUILD_DIR/installer/ubuntu"; \
	cp installer/ubuntu/*.service "$$BUILD_DIR/installer/ubuntu/"; \
	cp installer/ubuntu/*.example "$$BUILD_DIR/installer/ubuntu/"; \
	cp installer/ubuntu/*.conf "$$BUILD_DIR/installer/ubuntu/" 2>/dev/null || true; \
		mkdir -p "$$BUILD_DIR/installer/airgap-bundle"; \
		cp installer/airgap-bundle/install.sh "$$BUILD_DIR/installer/airgap-bundle/"; \
		mkdir -p "$$BUILD_DIR/installer/openbao"; \
		cp installer/openbao/openbao.hcl "$$BUILD_DIR/installer/openbao/"; \
		cp installer/openbao/install-openbao-linux.sh "$$BUILD_DIR/installer/openbao/"; \
		cp installer/openbao/sysmanage-openbao-init.service "$$BUILD_DIR/installer/openbao/"; \
		mkdir -p "$$BUILD_DIR/installer/restart-helper"; \
		cp installer/restart-helper/* "$$BUILD_DIR/installer/restart-helper/"; \
		mkdir -p "$$BUILD_DIR/installer/python"; \
		cp installer/python/install-python-linux.sh "$$BUILD_DIR/installer/python/"; \
	echo "✓ Packaging files copied"; \
	echo ""; \
	echo "Building package..."; \
	cd "$$BUILD_DIR" && dpkg-buildpackage -d -us -uc -b; \
	echo ""; \
	echo "Moving package to output directory..."; \
	mv "$$BUILD_TEMP"/sysmanage_*.deb "$$OUTPUT_DIR/"; \
	mv "$$BUILD_TEMP"/sysmanage-canary_*.deb "$$OUTPUT_DIR/"; \
	mv "$$BUILD_TEMP"/sysmanage_*.buildinfo "$$OUTPUT_DIR/" 2>/dev/null || true; \
	mv "$$BUILD_TEMP"/sysmanage_*.changes "$$OUTPUT_DIR/" 2>/dev/null || true; \
	echo ""; \
	echo "Cleaning up build directory..."; \
	rm -rf "$$BUILD_TEMP"; \
	echo ""; \
	echo "✓ Package built successfully!"; \
	echo ""; \
	echo "Package location: $$OUTPUT_DIR/sysmanage_$$VERSION-1_all.deb"; \
	echo ""; \
	echo "To install:"; \
	echo "  sudo dpkg -i $$OUTPUT_DIR/sysmanage_$$VERSION-1_all.deb"; \
	echo "  sudo apt-get install -f  # If dependencies are missing"; \
	echo ""; \
	echo "After installation:"; \
	echo "  1. Configure /etc/sysmanage.yaml (use https://sysmanage.org/config-builder.html)"; \
	echo "  2. Set up PostgreSQL database"; \
	echo "  3. Run: cd /opt/sysmanage && sudo -u sysmanage .venv/bin/python -m alembic upgrade head"; \
	echo "  4. Start: sudo systemctl start sysmanage"

# Build OpenBSD port tarball
installer-openbsd:
	@echo "=== Building OpenBSD Port Tarball ==="
	@echo ""
	@CURRENT_DIR=$$(pwd); \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	PORT_DIR="$$CURRENT_DIR/installer/openbsd"; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "WARNING: No VERSION env, no git tags found, using default: $$VERSION"; \
		else \
			echo "Building version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Note: this port builds fully OFFLINE from a pre-built libs distfile"; \
	echo "(backend + web UI + pure-Python bundle) that the release publishes to"; \
	echo "R2; the tarball here is just the port recipe, so no local build is"; \
	echo "needed.  A valid installer/openbsd/distinfo (produced by the"; \
	echo "build-openbsd-libs CI job) must be present for end users to build."; \
	echo ""; \
	echo "Updating port Makefile with version $$VERSION..."; \
	sed -i.bak "s/^V =.*/V = $$VERSION/" "$$PORT_DIR/Makefile"; \
	rm -f "$$PORT_DIR/Makefile.bak"; \
	echo "✓ Version updated"; \
	echo ""; \
	echo "Creating output directory..."; \
	mkdir -p "$$OUTPUT_DIR"; \
	echo "✓ Output directory ready: $$OUTPUT_DIR"; \
	echo ""; \
	echo "Creating port tarball..."; \
	cd installer && tar czf "$$OUTPUT_DIR/sysmanage-openbsd-port-$$VERSION.tar.gz" openbsd/; \
	cd "$$CURRENT_DIR"; \
	echo ""; \
	echo "✓ OpenBSD port tarball created: $$OUTPUT_DIR/sysmanage-openbsd-port-$$VERSION.tar.gz"; \
	echo ""; \
	ls -lh "$$OUTPUT_DIR/sysmanage-openbsd-port-$$VERSION.tar.gz"; \
	echo ""; \
	echo "==================================="; \
	echo "OpenBSD Port Build Complete!"; \
	echo "==================================="; \
	echo ""; \
	echo "To use this port:"; \
	echo "  1. Extract to OpenBSD ports tree:"; \
	echo "     cd /usr/ports/mystuff && mkdir -p www"; \
	echo "     tar xzf $$OUTPUT_DIR/sysmanage-openbsd-port-$$VERSION.tar.gz -C www/"; \
	echo ""; \
	echo "  2. Generate checksums:"; \
	echo "     cd /usr/ports/mystuff/www/openbsd"; \
	echo "     doas make makesum"; \
	echo ""; \
	echo "  3. Build and install:"; \
	echo "     doas make install"; \
	echo ""; \
	echo "See installer/openbsd/README.md for full instructions"

# Build CentOS/RHEL/Fedora RPM package.  Every rpmbuild here passes
# --define "_rpmformat 4": rpm 6 (Ubuntu 26.04) builds the v6 package format by
# default, and EL and SUSE run rpm 4, which reads v4; rpm 4 ignores the define.
installer-rpm-centos:
	@echo "=== Building CentOS/RHEL/Fedora .rpm Package ==="
	@echo ""
	@echo "Checking build dependencies..."
	@command -v rpmbuild >/dev/null 2>&1 || { \
		echo "ERROR: rpmbuild not found."; \
		echo "Install with: sudo dnf install -y rpm-build rpmdevtools python3-devel python3-setuptools"; \
		echo "Or run: make install-dev"; \
		exit 1; \
	}
	@echo "✓ Build tools available"
	@echo ""
	@set -e; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Building version: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Building frontend..."; \
	$(call frontend_build,npm run build); \
	echo "✓ Frontend build complete"; \
	echo ""; \
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	echo "✓ SBOM files generated"; \
	echo ""; \
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	echo "✓ requirements-prod.txt generated"; \
	echo ""; \
	echo "Setting up RPM build tree..."; \
	CURRENT_DIR=$$(pwd); \
	BUILD_TEMP="$$CURRENT_DIR/installer/dist/rpmbuild"; \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	mkdir -p "$$OUTPUT_DIR"; \
	rm -rf "$$BUILD_TEMP"; \
	mkdir -p "$$BUILD_TEMP"/BUILD "$$BUILD_TEMP"/RPMS "$$BUILD_TEMP"/SOURCES "$$BUILD_TEMP"/SPECS "$$BUILD_TEMP"/SRPMS; \
	echo "✓ RPM build tree created"; \
	echo ""; \
	echo "Creating source tarball..."; \
	TAR_NAME="sysmanage-$$VERSION"; \
	TAR_DIR="$$BUILD_TEMP/SOURCES/$$TAR_NAME"; \
	mkdir -p "$$TAR_DIR"; \
	rsync -a --exclude='node_modules' --exclude='htmlcov' --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='.venv' --exclude='installer/dist' backend/ "$$TAR_DIR/backend/"; \
	mkdir -p "$$TAR_DIR/frontend"; \
	rsync -a --exclude='node_modules' --exclude='src' frontend/dist/ "$$TAR_DIR/frontend/dist/"; \
	rsync -a --exclude='node_modules' --exclude='src' frontend/public/ "$$TAR_DIR/frontend/public/"; \
	cp alembic.ini "$$TAR_DIR/"; \
	cp requirements.txt "$$TAR_DIR/"; \
	cp requirements-prod.txt "$$TAR_DIR/"; \
	cp requirements-lock.txt "$$TAR_DIR/"; \
	cp requirements-lock-pip.txt "$$TAR_DIR/"; \
	cp -r alembic "$$TAR_DIR/"; \
	cp -r config "$$TAR_DIR/"; \
	cp -r scripts "$$TAR_DIR/"; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' canary/ "$$TAR_DIR/canary/"; \
	cp -r sbom "$$TAR_DIR/"; \
	cp README.md "$$TAR_DIR/" 2>/dev/null || touch "$$TAR_DIR/README.md"; \
	cp LICENSE "$$TAR_DIR/" 2>/dev/null || touch "$$TAR_DIR/LICENSE"; \
	mkdir -p "$$TAR_DIR/installer/centos"; \
	cp installer/centos/*.service "$$TAR_DIR/installer/centos/"; \
	cp installer/centos/*.conf "$$TAR_DIR/installer/centos/"; \
	cp installer/centos/*.example "$$TAR_DIR/installer/centos/"; \
		mkdir -p "$$TAR_DIR/installer/airgap-bundle"; \
		cp installer/airgap-bundle/install.sh "$$TAR_DIR/installer/airgap-bundle/"; \
	mkdir -p "$$TAR_DIR/installer/openbao"; \
	cp installer/openbao/openbao.hcl "$$TAR_DIR/installer/openbao/"; \
	cp installer/openbao/install-openbao-linux.sh "$$TAR_DIR/installer/openbao/"; \
	mkdir -p "$$TAR_DIR/installer/python"; \
	cp installer/python/install-python-linux.sh "$$TAR_DIR/installer/python/"; \
	cp installer/openbao/sysmanage-openbao-init.service "$$TAR_DIR/installer/openbao/"; \
	mkdir -p "$$TAR_DIR/installer/restart-helper"; \
	cp installer/restart-helper/* "$$TAR_DIR/installer/restart-helper/"; \
	cd "$$BUILD_TEMP/SOURCES" && tar czf "sysmanage-$$VERSION.tar.gz" "$$TAR_NAME/"; \
	rm -rf "$$TAR_DIR"; \
	echo "✓ Source tarball created"; \
	echo ""; \
	echo "Updating spec file with version..."; \
	cp "$$CURRENT_DIR/installer/centos/sysmanage.spec" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	DATE=$$(date "+%a %b %d %Y"); \
	sed -i "s/^Version:.*/Version:        $$VERSION/" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	sed -i "s/^\\* Tue Oct 29 2025/\\* $$DATE/" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	echo "✓ Spec file updated to version $$VERSION"; \
	echo ""; \
	echo "Building RPM package..."; \
	cd "$$BUILD_TEMP" && rpmbuild --define "_topdir $$BUILD_TEMP" --define "_rpmformat 4" --nodeps -bb SPECS/sysmanage.spec 2>&1 | tee build.log; \
	BUILD_STATUS=$$?; \
	if [ $$BUILD_STATUS -eq 0 ]; then \
		echo ""; \
		echo "✓ Package built successfully!"; \
		echo ""; \
		echo "Moving package to output directory..."; \
		RPM_FILE=$$(find "$$BUILD_TEMP/RPMS" -name "sysmanage-$$VERSION-*.rpm" | head -1); \
		if [ -n "$$RPM_FILE" ]; then \
			cp "$$RPM_FILE" "$$OUTPUT_DIR/"; \
			RPM_BASENAME=$$(basename "$$RPM_FILE"); \
			echo "✓ Package moved to: $$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			cd "$$OUTPUT_DIR" && sha256sum "$$RPM_BASENAME" > "$$RPM_BASENAME.sha256"; \
			echo "✓ SHA256 checksum: $$OUTPUT_DIR/$$RPM_BASENAME.sha256"; \
			echo ""; \
			echo "==================================="; \
			echo "CentOS/RHEL RPM Build Complete!"; \
			echo "==================================="; \
			echo ""; \
			ls -lh "$$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			rpm -qip "$$OUTPUT_DIR/$$RPM_BASENAME" | head -20; \
			echo ""; \
			echo "To install:"; \
			echo "  sudo dnf install $$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			echo "After installation:"; \
			echo "  1. Configure /etc/sysmanage.yaml"; \
			echo "  2. Set up PostgreSQL database"; \
			echo "  3. Run: cd /opt/sysmanage && sudo -u sysmanage .venv/bin/python -m alembic upgrade head"; \
			echo "  4. Start: sudo systemctl start sysmanage"; \
		else \
			echo "ERROR: Could not find built RPM package"; \
			exit 1; \
		fi; \
	else \
		echo ""; \
		echo "ERROR: RPM build failed!"; \
		echo "Check the build log: $$BUILD_TEMP/build.log"; \
		tail -50 "$$BUILD_TEMP/build.log"; \
		exit 1; \
	fi

# Build OpenSUSE/SLES RPM package with vendor dependencies
installer-rpm-opensuse:
	@echo "=== Building OpenSUSE/SLES .rpm Package ==="
	@echo ""
	@echo "Checking build dependencies..."
	@command -v rpmbuild >/dev/null 2>&1 || { \
		echo "ERROR: rpmbuild not found."; \
		echo "Install with: sudo zypper install rpm-build python311-devel python311-pip"; \
		echo "Or run: make install-dev"; \
		exit 1; \
	}
	@echo "✓ Build tools available"
	@echo ""
	@set -e; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Building version: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	echo "✓ requirements-prod.txt generated"; \
	echo ""; \
	echo "Building frontend..."; \
	$(call frontend_build,npm run build); \
	echo "✓ Frontend build complete"; \
	echo ""; \
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	echo "✓ SBOM files generated"; \
	echo ""; \
	echo "Downloading Python vendor dependencies for offline installation..."; \
	VENDOR_DIR="$$(pwd)/vendor"; \
	rm -rf "$$VENDOR_DIR"; \
	mkdir -p "$$VENDOR_DIR"; \
	: "Hash-pinned (ROADMAP 28.28), as the release builds it for OBS"; \
	: "(build-and-release.yml deploy-obs): pip from requirements-lock-pip.txt"; \
	: "and requirements-lock.txt's wheels for the spec's interpreters (3.11,"; \
	: "the pinned 3.12, 3.13) on both processors, every file then held to"; \
	: "both its digests.  The spec installs them with --require-hashes."; \
	pip3 download --require-hashes -r requirements-lock-pip.txt -d "$$VENDOR_DIR" --only-binary=:all:; \
	for PYV in 311 312 313; do \
		for ARCH in x86_64 aarch64; do \
			pip3 download --require-hashes -r requirements-lock.txt -d "$$VENDOR_DIR" \
				--python-version "$$PYV" \
				--platform "manylinux2014_$$ARCH" \
				--platform "manylinux_2_17_$$ARCH" \
				--platform "manylinux_2_24_$$ARCH" \
				--platform "manylinux_2_28_$$ARCH" \
				--only-binary=:all: || exit 1; \
		done; \
	done; \
	$(PYTHON3) -I scripts/requirements_lock.py verify "$$VENDOR_DIR" requirements-lock.txt requirements-lock-pip.txt || exit 1; \
	echo "✓ Vendor dependencies downloaded"; \
	echo ""; \
	echo "Setting up RPM build tree..."; \
	CURRENT_DIR=$$(pwd); \
	BUILD_TEMP="$$CURRENT_DIR/installer/dist/rpmbuild-opensuse"; \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	mkdir -p "$$OUTPUT_DIR"; \
	rm -rf "$$BUILD_TEMP"; \
	mkdir -p "$$BUILD_TEMP"/BUILD "$$BUILD_TEMP"/RPMS "$$BUILD_TEMP"/SOURCES "$$BUILD_TEMP"/SPECS "$$BUILD_TEMP"/SRPMS; \
	echo "✓ RPM build tree created"; \
	echo ""; \
	echo "Creating source tarball..."; \
	TAR_NAME="sysmanage-$$VERSION"; \
	TAR_DIR="$$BUILD_TEMP/SOURCES/$$TAR_NAME"; \
	mkdir -p "$$TAR_DIR"; \
	rsync -a --exclude='node_modules' --exclude='htmlcov' --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='.venv' --exclude='installer/dist' backend/ "$$TAR_DIR/backend/"; \
	mkdir -p "$$TAR_DIR/frontend"; \
	rsync -a --exclude='node_modules' --exclude='src' frontend/dist/ "$$TAR_DIR/frontend/dist/"; \
	rsync -a --exclude='node_modules' --exclude='src' frontend/public/ "$$TAR_DIR/frontend/public/"; \
	cp alembic.ini "$$TAR_DIR/"; \
	cp requirements.txt "$$TAR_DIR/"; \
	cp requirements-prod.txt "$$TAR_DIR/"; \
	cp requirements-lock.txt "$$TAR_DIR/"; \
	cp requirements-lock-pip.txt "$$TAR_DIR/"; \
	cp -r alembic "$$TAR_DIR/"; \
	cp -r config "$$TAR_DIR/"; \
	cp -r scripts "$$TAR_DIR/"; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' canary/ "$$TAR_DIR/canary/"; \
	cp -r sbom "$$TAR_DIR/"; \
	cp README.md "$$TAR_DIR/" 2>/dev/null || touch "$$TAR_DIR/README.md"; \
	cp LICENSE "$$TAR_DIR/" 2>/dev/null || touch "$$TAR_DIR/LICENSE"; \
	mkdir -p "$$TAR_DIR/installer/opensuse"; \
	cp installer/opensuse/*.service "$$TAR_DIR/installer/opensuse/"; \
	cp installer/opensuse/*.conf "$$TAR_DIR/installer/opensuse/"; \
	cp installer/opensuse/*.example "$$TAR_DIR/installer/opensuse/"; \
		mkdir -p "$$TAR_DIR/installer/airgap-bundle"; \
		cp installer/airgap-bundle/install.sh "$$TAR_DIR/installer/airgap-bundle/"; \
	mkdir -p "$$TAR_DIR/installer/openbao"; \
	cp installer/openbao/openbao.hcl "$$TAR_DIR/installer/openbao/"; \
	cp installer/openbao/install-openbao-linux.sh "$$TAR_DIR/installer/openbao/"; \
	mkdir -p "$$TAR_DIR/installer/python"; \
	cp installer/python/install-python-linux.sh "$$TAR_DIR/installer/python/"; \
	cp installer/openbao/sysmanage-openbao-init.service "$$TAR_DIR/installer/openbao/"; \
	mkdir -p "$$TAR_DIR/installer/restart-helper"; \
	cp installer/restart-helper/* "$$TAR_DIR/installer/restart-helper/"; \
	cd "$$BUILD_TEMP/SOURCES" && tar czf "sysmanage-$$VERSION.tar.gz" "$$TAR_NAME/"; \
	rm -rf "$$TAR_DIR"; \
	echo "✓ Source tarball created"; \
	echo ""; \
	echo "Creating vendor tarball..."; \
	cd "$$CURRENT_DIR" && tar czf "$$BUILD_TEMP/SOURCES/sysmanage-vendor-$$VERSION.tar.gz" vendor/; \
	echo "✓ Vendor tarball created"; \
	echo ""; \
	echo "Updating spec file with version..."; \
	cp "$$CURRENT_DIR/installer/opensuse/sysmanage.spec" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	DATE=$$(date "+%a %b %d %Y"); \
	sed -i "s/^Version:.*/Version:        $$VERSION/" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	sed -i "s/^\\* Tue Oct 29 2025/\\* $$DATE/" "$$BUILD_TEMP/SPECS/sysmanage.spec"; \
	echo "✓ Spec file updated to version $$VERSION"; \
	echo ""; \
	echo "Building RPM package..."; \
	cd "$$BUILD_TEMP" && rpmbuild --define "_topdir $$BUILD_TEMP" --define "_rpmformat 4" --nodeps -bb SPECS/sysmanage.spec 2>&1 | tee build.log; \
	BUILD_STATUS=$$?; \
	if [ $$BUILD_STATUS -eq 0 ]; then \
		echo ""; \
		echo "✓ Package built successfully!"; \
		echo ""; \
		echo "Moving package to output directory..."; \
		RPM_FILE=$$(find "$$BUILD_TEMP/RPMS" -name "sysmanage-$$VERSION-*.rpm" | head -1); \
		if [ -n "$$RPM_FILE" ]; then \
			cp "$$RPM_FILE" "$$OUTPUT_DIR/"; \
			RPM_BASENAME=$$(basename "$$RPM_FILE"); \
			echo "✓ Package moved to: $$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			cd "$$OUTPUT_DIR" && sha256sum "$$RPM_BASENAME" > "$$RPM_BASENAME.sha256"; \
			echo "✓ SHA256 checksum: $$OUTPUT_DIR/$$RPM_BASENAME.sha256"; \
			echo ""; \
			echo "==================================="; \
			echo "OpenSUSE/SLES RPM Build Complete!"; \
			echo "==================================="; \
			echo ""; \
			ls -lh "$$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			rpm -qip "$$OUTPUT_DIR/$$RPM_BASENAME" | head -20; \
			echo ""; \
			echo "To install:"; \
			echo "  sudo zypper install $$OUTPUT_DIR/$$RPM_BASENAME"; \
			echo ""; \
			echo "After installation:"; \
			echo "  1. Configure /etc/sysmanage.yaml"; \
			echo "  2. Set up PostgreSQL database"; \
			echo "  3. Run: cd /opt/sysmanage && sudo -u sysmanage .venv/bin/python -m alembic upgrade head"; \
			echo "  4. Start: sudo systemctl start sysmanage"; \
		else \
			echo "ERROR: Could not find built RPM package"; \
			exit 1; \
		fi; \
	else \
		echo ""; \
		echo "ERROR: RPM build failed!"; \
		echo "Check the build log: $$BUILD_TEMP/build.log"; \
		tail -50 "$$BUILD_TEMP/build.log"; \
		exit 1; \
	fi; \
	rm -rf "$$VENDOR_DIR"

# FreeBSD .pkg package
installer-freebsd: build
	@echo "=== Building FreeBSD Package ==="
	@echo ""
	@echo "Creating FreeBSD .pkg package for sysmanage..."
	@echo ""
	@CURRENT_DIR=$$(pwd); \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	BUILD_DIR="$$CURRENT_DIR/build/freebsd"; \
	PACKAGE_ROOT="$$BUILD_DIR/package-root"; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.9.0"; \
			echo "WARNING: No VERSION env, no git tags found, using default: $$VERSION"; \
		else \
			echo "Building version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Cleaning build directory..."; \
	rm -rf "$$BUILD_DIR"; \
	mkdir -p "$$PACKAGE_ROOT"; \
	echo "✓ Build directory prepared: $$BUILD_DIR"; \
	echo ""; \
	echo "Checking prerequisites..."; \
	if [ ! -d frontend/dist ]; then \
		echo "ERROR: Frontend not built. Run 'make build' first."; \
		exit 1; \
	fi; \
	echo "✓ Frontend build found"; \
	echo ""; \
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	echo "✓ SBOM files generated"; \
	echo ""; \
	echo "Creating package directory structure..."; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/lib/sysmanage"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/etc/sysmanage"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/etc/rc.d"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/etc/nginx"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/etc/openbao"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/share/doc/sysmanage/sbom"; \
	echo "✓ Package directories created"; \
	echo ""; \
	echo "Copying backend files..."; \
	cp -R backend "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	cp -R alembic "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	cp alembic.ini "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	cp requirements.txt "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	cp -R config "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	cp -R scripts "$$PACKAGE_ROOT/usr/local/lib/sysmanage/"; \
	echo "✓ Backend files copied"; \
	echo ""; \
	echo "Copying frontend files..."; \
	cp -R frontend/dist "$$PACKAGE_ROOT/usr/local/lib/sysmanage/frontend"; \
	cp -R frontend/public "$$PACKAGE_ROOT/usr/local/lib/sysmanage/frontend-public"; \
	echo "✓ Frontend files copied"; \
	echo ""; \
	echo "Copying configuration files..."; \
	cp installer/freebsd/sysmanage.yaml.example "$$PACKAGE_ROOT/usr/local/etc/sysmanage/"; \
	sed -e 's|%%PREFIX%%/www/sysmanage|/usr/local/lib/sysmanage/frontend|' -e 's|%%PREFIX%%|/usr/local|g' \
		installer/freebsd/sysmanage-nginx.conf > "$$PACKAGE_ROOT/usr/local/etc/nginx/sysmanage-nginx.conf"; \
	if grep -q '%%' "$$PACKAGE_ROOT/usr/local/etc/nginx/sysmanage-nginx.conf"; then \
		echo "ERROR: port tokens left in the packaged nginx config"; exit 1; \
	fi; \
	cp installer/freebsd/sysmanage.rc "$$PACKAGE_ROOT/usr/local/etc/rc.d/sysmanage"; \
	chmod +x "$$PACKAGE_ROOT/usr/local/etc/rc.d/sysmanage"; \
	cp installer/freebsd/sysmanage_openbao.rc "$$PACKAGE_ROOT/usr/local/etc/rc.d/sysmanage_openbao"; \
	chmod +x "$$PACKAGE_ROOT/usr/local/etc/rc.d/sysmanage_openbao"; \
	cp installer/openbao/openbao.hcl "$$PACKAGE_ROOT/usr/local/etc/openbao/openbao.hcl"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/lib/sysmanage-canary" "$$PACKAGE_ROOT/usr/local/bin" \
		"$$PACKAGE_ROOT/usr/local/share/sysmanage-canary"; \
	cp -R canary/sysmanage_canary "$$PACKAGE_ROOT/usr/local/lib/sysmanage-canary/"; \
	find "$$PACKAGE_ROOT/usr/local/lib/sysmanage-canary" -name __pycache__ -prune -exec rm -rf {} +; \
	install -m 755 canary/bin/sysmanage-canary "$$PACKAGE_ROOT/usr/local/bin/sysmanage-canary"; \
	install -m 755 scripts/sysmanage-migrate "$$PACKAGE_ROOT/usr/local/bin/sysmanage-migrate"; \
	mkdir -p "$$PACKAGE_ROOT/usr/local/sbin" "$$PACKAGE_ROOT/usr/local/etc/cron.d"; \
	install -m 755 installer/restart-helper/sysmanage-restart-helper.sh "$$PACKAGE_ROOT/usr/local/sbin/sysmanage-restart-helper"; \
	install -m 644 installer/restart-helper/sysmanage-restart.cron "$$PACKAGE_ROOT/usr/local/etc/cron.d/sysmanage-restart"; \
	install -m 755 canary/service/freebsd-sysmanage_canary.rc "$$PACKAGE_ROOT/usr/local/etc/rc.d/sysmanage_canary"; \
	install -m 644 canary/sysmanage-canary.yaml.example "$$PACKAGE_ROOT/usr/local/share/sysmanage-canary/"; \
	echo "✓ Configuration files copied"; \
	echo ""; \
	echo "Copying SBOM..."; \
	if [ -f sbom/backend-sbom.json ]; then \
		cp sbom/backend-sbom.json "$$PACKAGE_ROOT/usr/local/share/doc/sysmanage/sbom/"; \
	fi; \
	if [ -f sbom/frontend-sbom.json ]; then \
		cp sbom/frontend-sbom.json "$$PACKAGE_ROOT/usr/local/share/doc/sysmanage/sbom/"; \
	fi; \
	echo "✓ SBOM files copied"; \
	echo ""; \
	echo "Building FreeBSD package..."; \
	find "$$PACKAGE_ROOT" -name __pycache__ -prune -exec rm -rf {} +; \
	if [ -n "$(BSD_SYSTEM_PYTHON)" ]; then \
		echo "FreeBSD $(BSD_SYSTEM_PYTHON): the release's own Python (ROADMAP 28.18)"; \
		python3 installer/freebsd/build_pkg_manifest.py "$$PACKAGE_ROOT" "$$VERSION" --system-python "$(BSD_SYSTEM_PYTHON)" || exit 1; \
	else \
		if [ -z "$(BSD_RUNTIME)" ] || [ ! -f "$(BSD_RUNTIME)" ]; then \
			echo "ERROR: this FreeBSD package carries its own Python (ROADMAP 28.18)."; \
			echo "  Where the release's own python3.12 links OpenSSL 3.5 (FreeBSD 15):"; \
			echo "       make installer-freebsd BSD_SYSTEM_PYTHON=15"; \
			echo "  Otherwise (FreeBSD 14):"; \
			echo "  1. Build it in a FreeBSD 14 VM, as root (see the bsd-runtime job in"; \
			echo "     .github/workflows/build-and-release.yml for the arguments):"; \
			echo "       sh installer/bsd-python/build-runtime.sh /usr/local/lib/sysmanage/python OUT.tar.gz requirements-prod.txt"; \
			echo "  2. make installer-freebsd BSD_RUNTIME=/path/to/OUT.tar.gz"; \
			exit 1; \
		fi; \
		tar -xzf "$(BSD_RUNTIME)" -C "$$PACKAGE_ROOT" usr/local/lib/sysmanage/python || exit 1; \
		python3 installer/freebsd/build_pkg_manifest.py "$$PACKAGE_ROOT" "$$VERSION" || exit 1; \
	fi; \
	TAR=$$(command -v bsdtar || echo tar); \
	(cd "$$PACKAGE_ROOT" && $$TAR --zstd -cPf "$$BUILD_DIR/sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg" --format=pax \
		--uid=0 --gid=0 -s ',^usr,/usr,' +COMPACT_MANIFEST +MANIFEST usr) || exit 1; \
	LISTED=$$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["files"]))' "$$PACKAGE_ROOT/+MANIFEST"); \
	PACKED=$$($$TAR -tf "$$BUILD_DIR/sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg" | grep -v '/$$' | grep -c '^/usr/'); \
	echo "manifest lists $$LISTED files; archive holds $$PACKED"; \
	if [ "$$LISTED" -eq 0 ] || [ "$$LISTED" -ne "$$PACKED" ]; then \
		echo "ERROR: FreeBSD package manifest and archive disagree"; exit 1; \
	fi; \
	if [ $$? -eq 0 ]; then \
		PACKAGE_FILE=$$(ls -1 $$BUILD_DIR/sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg 2>/dev/null | head -1); \
		if [ -n "$$PACKAGE_FILE" ]; then \
			mkdir -p "$$OUTPUT_DIR"; \
			mv "$$PACKAGE_FILE" "$$OUTPUT_DIR/"; \
			if command -v sha256 >/dev/null 2>&1; then \
				cd "$$OUTPUT_DIR" && sha256 sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg > sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg.sha256; \
			else \
				cd "$$OUTPUT_DIR" && sha256sum sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg > sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg.sha256; \
			fi; \
			echo ""; \
			echo "✓ FreeBSD package created successfully: $$OUTPUT_DIR/sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg"; \
			echo ""; \
			echo "Installation commands:"; \
			echo "  pkg install -y $$OUTPUT_DIR/sysmanage-$$VERSION$(FREEBSD_PKG_SUFFIX).pkg   (as root; not pkg add)"; \
			echo "  sudo sysrc sysmanage_enable=YES"; \
			echo "  sudo sysrc nginx_enable=YES"; \
			echo "  sudo service sysmanage start"; \
			echo "  sudo service nginx start"; \
		else \
			echo "ERROR: Package file not found after creation"; \
			exit 1; \
		fi; \
	else \
		echo "ERROR: Package creation failed"; \
		exit 1; \
	fi

# macOS .pkg package.  Runs on a Mac (Xcode's pkgbuild/productbuild) or on
# Linux under installer/macos-linux/build-pkg.sh (flatpkg.py stands in for
# them); the web UI comes from frontend_build, so FRONTEND_PREBUILT=1 makes
# both builds package the release's one prebuilt frontend.
installer-macos:
	@echo "=== Building macOS Package ==="
	@echo ""
	@echo "Creating macOS .pkg installer for sysmanage..."
	@echo ""
	@echo "Checking build dependencies..."; \
	command -v pkgbuild >/dev/null 2>&1 || { \
		echo "ERROR: pkgbuild not found."; \
		echo "Install with: xcode-select --install"; \
		exit 1; \
	}; \
	command -v productbuild >/dev/null 2>&1 || { \
		echo "ERROR: productbuild not found."; \
		echo "Install with: xcode-select --install"; \
		exit 1; \
	}; \
	echo "✓ Build tools available"; \
	echo ""; \
	CURRENT_DIR=$$(pwd); \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	BUILD_TEMP="$$OUTPUT_DIR/build-temp-macos"; \
	PAYLOAD_DIR="$$BUILD_TEMP/payload"; \
	SCRIPTS_DIR="$$BUILD_TEMP/scripts"; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.9.0"; \
			echo "WARNING: No VERSION env, no git tags found, using default: $$VERSION"; \
		else \
			echo "Building version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Checking prerequisites..."; \
	$(call frontend_build,npm ci --legacy-peer-deps && npm run build); \
	echo "✓ Frontend build found"; \
	echo ""; \
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	echo "✓ SBOM files generated"; \
	echo ""; \
	echo "Cleaning build directory..."; \
	rm -rf "$$BUILD_TEMP"; \
	mkdir -p "$$PAYLOAD_DIR"; \
	mkdir -p "$$SCRIPTS_DIR"; \
	mkdir -p "$$OUTPUT_DIR"; \
	echo "✓ Build directories created"; \
	echo ""; \
	echo "Creating payload structure..."; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/lib/sysmanage"; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/etc/sysmanage"; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/share/doc/sysmanage/sbom"; \
	mkdir -p "$$PAYLOAD_DIR/var/lib/sysmanage"; \
	mkdir -p "$$PAYLOAD_DIR/var/log/sysmanage"; \
	mkdir -p "$$PAYLOAD_DIR/Library/LaunchDaemons"; \
	echo "✓ Payload directories created"; \
	echo ""; \
	echo "Copying backend files..."; \
	rsync -a --exclude='htmlcov' --exclude='__pycache__' --exclude='*.pyc' --exclude='.pytest_cache' --exclude='node_modules' --exclude='.venv' backend/ "$$PAYLOAD_DIR/usr/local/lib/sysmanage/backend/" || exit 1; \
	rsync -a alembic/ "$$PAYLOAD_DIR/usr/local/lib/sysmanage/alembic/" || exit 1; \
	cp alembic.ini "$$PAYLOAD_DIR/usr/local/lib/sysmanage/"; \
	cp requirements.txt "$$PAYLOAD_DIR/usr/local/lib/sysmanage/"; \
	cp requirements-prod.txt "$$PAYLOAD_DIR/usr/local/lib/sysmanage/"; \
	cp requirements-lock.txt "$$PAYLOAD_DIR/usr/local/lib/sysmanage/"; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' scripts/ "$$PAYLOAD_DIR/usr/local/lib/sysmanage/scripts/" || exit 1; \
	: "The helper that picks (or installs) the server's Python (ROADMAP 28.18)."; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/lib/sysmanage/installer/python"; \
	install -m 755 installer/python/install-python-macos.sh "$$PAYLOAD_DIR/usr/local/lib/sysmanage/installer/python/"; \
	echo "✓ Backend files copied"; \
	echo ""; \
	echo "Copying frontend files..."; \
	: "rsync makes only the last folder: v3.16.1.64 shipped no web UI (2026-12-29)."; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/lib/sysmanage/frontend"; \
	rsync -a --exclude='node_modules' --exclude='coverage' frontend/dist/ "$$PAYLOAD_DIR/usr/local/lib/sysmanage/frontend/dist/" || exit 1; \
	rsync -a --exclude='node_modules' --exclude='coverage' frontend/public/ "$$PAYLOAD_DIR/usr/local/lib/sysmanage/frontend/public/" || exit 1; \
	[ -f "$$PAYLOAD_DIR/usr/local/lib/sysmanage/frontend/dist/index.html" ] || { echo "ERROR: the payload has no frontend/dist/index.html"; exit 1; }; \
	echo "✓ Frontend files copied"; \
	echo ""; \
	echo "Copying configuration files..."; \
	cp installer/macos/sysmanage.yaml.example "$$PAYLOAD_DIR/usr/local/etc/sysmanage/"; \
	cp installer/macos/sysmanage-nginx.conf "$$PAYLOAD_DIR/usr/local/etc/sysmanage/"; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/etc/openbao"; \
	cp installer/openbao/openbao.hcl "$$PAYLOAD_DIR/usr/local/etc/openbao/openbao.hcl"; \
	echo "✓ Configuration files copied"; \
	echo ""; \
	echo "Copying SBOM files..."; \
	if [ -f sbom/backend-sbom.json ]; then \
		cp sbom/backend-sbom.json "$$PAYLOAD_DIR/usr/local/share/doc/sysmanage/sbom/"; \
	fi; \
	if [ -f sbom/frontend-sbom.json ]; then \
		cp sbom/frontend-sbom.json "$$PAYLOAD_DIR/usr/local/share/doc/sysmanage/sbom/"; \
	fi; \
	echo "✓ SBOM files copied"; \
	echo ""; \
	echo "Copying LaunchDaemon plist..."; \
	cp installer/macos/com.sysmanage.server.plist "$$PAYLOAD_DIR/Library/LaunchDaemons/com.sysmanage.server.plist"; \
	cp installer/macos/com.sysmanage.openbao.plist "$$PAYLOAD_DIR/Library/LaunchDaemons/com.sysmanage.openbao.plist"; \
	cp installer/restart-helper/com.sysmanage.restart.plist "$$PAYLOAD_DIR/Library/LaunchDaemons/com.sysmanage.restart.plist"; \
	mkdir -p "$$PAYLOAD_DIR/usr/local/sbin"; \
	install -m 755 installer/restart-helper/sysmanage-restart-helper.sh "$$PAYLOAD_DIR/usr/local/sbin/sysmanage-restart-helper"; \
	echo "✓ LaunchDaemon plist copied"; \
	echo ""; \
	echo "Copying postinstall script..."; \
	cp installer/macos/postinstall.sh "$$SCRIPTS_DIR/postinstall"; \
	chmod +x "$$SCRIPTS_DIR/postinstall"; \
	echo "✓ Postinstall script copied"; \
	echo ""; \
	: "Every Mach-O in the payload, codesigned inside-out with the Developer ID when"; \
	: "MACOS_CODESIGN_IDENTITY is set (the release job); otherwise only listed."; \
	bash scripts/macos-sign.sh payload "$$PAYLOAD_DIR" || exit 1; \
	echo "Building component package..."; \
	pkgbuild --root "$$PAYLOAD_DIR" \
		--scripts "$$SCRIPTS_DIR" \
		--identifier com.sysmanage.server \
		--version "$$VERSION" \
		--install-location / \
		"$$BUILD_TEMP/sysmanage-server-component.pkg"; \
	echo "✓ Component package created"; \
	echo ""; \
	echo "Copying distribution XML..."; \
	cp installer/macos/distribution.xml "$$BUILD_TEMP/distribution.xml"; \
	mkdir -p "$$BUILD_TEMP/resources"; \
	cp installer/macos/conclusion.html "$$BUILD_TEMP/resources/"; \
	echo "✓ Distribution XML copied"; \
	echo ""; \
	echo "Building final installer package..."; \
	productbuild --distribution "$$BUILD_TEMP/distribution.xml" \
		--resources "$$BUILD_TEMP/resources" \
		--package-path "$$BUILD_TEMP" \
		"$$OUTPUT_DIR/sysmanage-$$VERSION-macos.pkg"; \
	echo ""; \
	echo "✓ macOS package created successfully: $$OUTPUT_DIR/sysmanage-$$VERSION-macos.pkg"; \
	echo ""; \
	echo "Installation commands:"; \
	echo "  sudo installer -pkg $$OUTPUT_DIR/sysmanage-$$VERSION-macos.pkg -target /"; \
	echo ""; \
	ls -lh "$$OUTPUT_DIR/sysmanage-$$VERSION-macos.pkg"; \
	$(MAKE) installer-macos-canary VERSION="$$VERSION"

# sysmanage-canary for macOS (Phase 22.9): its OWN package, because the canary
# belongs on a different machine from the server it watches.  Nothing to
# build -- the library, the launcher, the example config and the launchd
# plist; the postinstall makes the account and a private venv.
installer-macos-canary:
	@set -e; \
	command -v pkgbuild >/dev/null 2>&1 || { echo "ERROR: pkgbuild not found (xcode-select --install)"; exit 1; }; \
	if [ -z "$$VERSION" ]; then \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		[ -n "$$VERSION" ] || VERSION="0.9.0"; \
	fi; \
	OUTPUT_DIR="$$(pwd)/installer/dist"; \
	BUILD_TEMP="$$OUTPUT_DIR/build-temp-macos-canary"; \
	PAYLOAD="$$BUILD_TEMP/payload"; \
	rm -rf "$$BUILD_TEMP"; \
	mkdir -p "$$PAYLOAD/usr/local/lib/sysmanage-canary" "$$PAYLOAD/usr/local/bin" \
		"$$PAYLOAD/usr/local/share/sysmanage-canary" "$$PAYLOAD/Library/LaunchDaemons" \
		"$$BUILD_TEMP/scripts"; \
	rsync -a --exclude='__pycache__' --exclude='*.pyc' canary/sysmanage_canary \
		"$$PAYLOAD/usr/local/lib/sysmanage-canary/"; \
	install -m 755 canary/bin/sysmanage-canary "$$PAYLOAD/usr/local/bin/"; \
	install -m 644 canary/sysmanage-canary.yaml.example "$$PAYLOAD/usr/local/share/sysmanage-canary/"; \
	install -m 644 canary/requirements-lock-canary.txt scripts/requirements_lock.py \
		"$$PAYLOAD/usr/local/share/sysmanage-canary/"; \
	install -m 644 canary/service/org.sysmanage.canary.plist "$$PAYLOAD/Library/LaunchDaemons/"; \
	install -m 755 installer/macos/canary-postinstall.sh "$$BUILD_TEMP/scripts/postinstall"; \
	bash scripts/macos-sign.sh payload "$$PAYLOAD"; \
	pkgbuild --root "$$PAYLOAD" --scripts "$$BUILD_TEMP/scripts" \
		--identifier org.sysmanage.canary --version "$$VERSION" --install-location / \
		"$$BUILD_TEMP/sysmanage-canary-component.pkg"; \
	mkdir -p "$$BUILD_TEMP/resources"; \
	cp installer/macos/canary-conclusion.html "$$BUILD_TEMP/resources/"; \
	productbuild --distribution installer/macos/distribution-canary.xml \
		--resources "$$BUILD_TEMP/resources" --package-path "$$BUILD_TEMP" \
		"$$OUTPUT_DIR/sysmanage-canary-$$VERSION-macos.pkg"; \
	rm -rf "$$BUILD_TEMP"; \
	echo "[OK] macOS canary package: $$OUTPUT_DIR/sysmanage-canary-$$VERSION-macos.pkg"

# NetBSD .tgz package
installer-netbsd: build
	@echo "=== Building NetBSD Package ==="
	@echo ""
	@echo "Creating NetBSD .tgz package for sysmanage..."
	@echo ""
	@CURRENT_DIR=$$(pwd); \
	OUTPUT_DIR="$$CURRENT_DIR/installer/dist"; \
	echo "Determining version..."; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "WARNING: No VERSION env, no git tags found, using default: $$VERSION"; \
		else \
			echo "Building version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo ""; \
	echo "Checking prerequisites..."; \
	if [ ! -d frontend/dist ]; then \
		echo "ERROR: Frontend not built. Run 'make build' first."; \
		exit 1; \
	fi; \
	echo "✓ Frontend build found"; \
	echo ""; \
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	if [ -z "$(BSD_RUNTIME)" ] || [ ! -f "$(BSD_RUNTIME)" ]; then \
		echo "ERROR: the NetBSD package carries its own Python (ROADMAP 28.18)."; \
		echo "  1. Build it in a NetBSD 10 VM, as root (see the bsd-runtime job in"; \
		echo "     .github/workflows/build-and-release.yml for the arguments):"; \
		echo "       sh installer/bsd-python/build-runtime.sh /usr/pkg/lib/sysmanage/python OUT.tar.gz requirements-prod.txt"; \
		echo "  2. make installer-netbsd BSD_RUNTIME=/path/to/OUT.tar.gz"; \
		exit 1; \
	fi; \
	PACKAGE=$$(python3 installer/netbsd/make_package.py --version "$$VERSION" \
		--runtime "$(BSD_RUNTIME)" --out "$$OUTPUT_DIR") || exit 1; \
	cd "$$OUTPUT_DIR" && sha256sum "$$(basename "$$PACKAGE")" > "$$(basename "$$PACKAGE").sha256"; \
	echo ""; \
	echo "NetBSD package created: $$PACKAGE"; \
	echo ""; \
	echo "Installation commands:"; \
	echo "  sudo pkg_add $$PACKAGE"; \
	echo "  sudo cp /usr/pkg/share/examples/rc.d/sysmanage /etc/rc.d/"; \
	echo "  sudo sh -c 'echo sysmanage=YES >> /etc/rc.conf'"; \
	echo "  sudo /etc/rc.d/sysmanage start"

# Build Alpine .apk packages using Docker (replicates CI/CD Alpine build)
# Supports ALPINE_VERSIONS env var (default: "3.22 3.23 3.24 3.25")
installer-alpine:
	@echo "=== Building Alpine .apk Packages via Docker ==="
	@echo ""
	@command -v docker >/dev/null 2>&1 || { \
		echo "ERROR: Docker not found."; \
		echo "Docker is required to build Alpine packages."; \
		echo "Install from: https://docs.docker.com/engine/install/"; \
		exit 1; \
	}
	@echo "✓ Docker available"
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Building version: $$VERSION"; \
		fi; \
	fi; \
	ALPINE_VERSIONS="$${ALPINE_VERSIONS:-3.22 3.23 3.24 3.25}"; \
	echo "Alpine versions: $$ALPINE_VERSIONS"; \
	echo ""; \
	mkdir -p installer/dist; \
	for ALPINE_VER in $$ALPINE_VERSIONS; do \
		echo "--- Building for Alpine $$ALPINE_VER ---"; \
		echo ""; \
		docker pull alpine:$$ALPINE_VER; \
		docker run --rm \
			-v "$$(pwd):/workspace" \
			-e VERSION="$$VERSION" \
			alpine:$$ALPINE_VER \
			/workspace/installer/alpine/docker-build.sh; \
		ALPINE_NODOT=$$(echo "$$ALPINE_VER" | tr -d '.'); \
		for pkg in sysmanage-*.apk; do \
			if [ -f "$$pkg" ]; then \
				NEWNAME="sysmanage-$${VERSION}-alpine$${ALPINE_NODOT}.apk"; \
				mv "$$pkg" "installer/dist/$$NEWNAME"; \
				echo "  Created: installer/dist/$$NEWNAME"; \
			fi; \
		done; \
		echo ""; \
	done; \
	echo "✓ Alpine packages built successfully!"; \
	echo ""; \
	ls -lh installer/dist/*alpine*.apk 2>/dev/null || echo "WARNING: No .apk files found in installer/dist/"

# Windows .msi installer (requires Windows with WiX Toolset)
installer-msi: installer-msi-all

# Build Windows .msi installer for x64
installer-msi-x64: build
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-msi.ps1 -Architecture x64
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-canary-msi.ps1 -Architecture x64

# Build Windows .msi installer for ARM64
installer-msi-arm64: build
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-msi.ps1 -Architecture arm64
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-canary-msi.ps1 -Architecture arm64

# Build Windows .msi installers for both x64 and ARM64
installer-msi-all: build
	@echo ""
	@echo "=================================================="
	@echo "Building Windows installers for all architectures"
	@echo "=================================================="
	@echo ""
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-msi.ps1 -Architecture x64
	@echo ""
	@echo "=================================================="
	@echo ""
	@powershell -ExecutionPolicy Bypass -File installer\windows\build-msi.ps1 -Architecture arm64
	@echo ""
	@echo "=================================================="
	@echo "All Windows installers built!"
	@echo "=================================================="

# Snap package targets
snap:
	@echo ""
	@echo "=================================================="
	@echo "Building Snap package"
	@echo "=================================================="
	@echo ""
	@if ! command -v snapcraft >/dev/null 2>&1; then \
		echo "ERROR: snapcraft not found"; \
		echo "Install with: sudo snap install snapcraft --classic"; \
		exit 1; \
	fi
	@if [ ! -f "installer/snap/snapcraft.yaml" ]; then \
		echo "ERROR: installer/snap/snapcraft.yaml not found"; \
		exit 1; \
	fi
	@echo "Cleaning old LXD containers..."
	@$(MAKE) snap-clean 2>/dev/null || true
	@echo "Generating requirements-prod.txt..."
	@$(PYTHON3) scripts/update-requirements-prod.py
	@echo "Copying snapcraft.yaml and icon to project root..."
	@cp installer/snap/snapcraft.yaml .
	@mkdir -p snap/gui
	@cp installer/snap/gui/icon.svg snap/gui/icon.svg
	@echo "Building snap package..."
	@echo "This will take several minutes due to Python compilation and LXD container setup..."
	@echo ""
	@snapcraft pack --verbose
	@echo ""
	@echo "✓ Snap package built successfully!"
	@echo ""
	@SNAP_FILE=$$(ls -t *.snap 2>/dev/null | head -1); \
	if [ -n "$$SNAP_FILE" ]; then \
		echo "Package: $$SNAP_FILE"; \
		ls -lh "$$SNAP_FILE"; \
		echo ""; \
	fi
	@echo "To install locally:"
	@echo "  make snap-install"
	@echo ""

snap-clean:
	@echo "Cleaning snap build artifacts..."
	@rm -rf parts/ prime/ stage/ *.snap snapcraft.yaml snap/ installer/snap/parts/ installer/snap/prime/ installer/snap/stage/ installer/snap/*.snap
	@echo "Cleaning LXD containers from snapcraft project..."
	@if command -v lxc >/dev/null 2>&1; then \
		lxc --project snapcraft list --format=csv -c n 2>/dev/null | tail -n +1 | while read container; do \
			if [ -n "$$container" ] && [ "$$container" != "{}" ]; then \
				echo "  Deleting container: $$container"; \
				lxc --project snapcraft delete "$$container" --force 2>/dev/null || true; \
			fi; \
		done; \
		echo "✓ LXD containers cleaned"; \
	else \
		echo "✓ LXD not available, skipping container cleanup"; \
	fi
	@echo "✓ Snap build artifacts cleaned"

snap-install:
	@echo "Installing snap package..."
	@if ! ls *.snap 1> /dev/null 2>&1; then \
		echo "ERROR: No snap file found. Run 'make snap' first."; \
		exit 1; \
	fi
	@# Back up existing config if it exists
	@if [ -f /var/snap/sysmanage/common/sysmanage.yaml ]; then \
		echo "Backing up existing configuration..."; \
		sudo cp /var/snap/sysmanage/common/sysmanage.yaml /tmp/sysmanage.yaml.backup; \
		echo "✓ Config backed up to /tmp/sysmanage.yaml.backup"; \
	fi
	@SNAP_FILE=$$(ls -t *.snap | head -1); \
	echo "Installing $$SNAP_FILE..."; \
	sudo snap install --dangerous $$SNAP_FILE
	@# Restore backed up config if it was saved
	@if [ -f /tmp/sysmanage.yaml.backup ]; then \
		echo "Restoring your configuration..."; \
		sudo cp /tmp/sysmanage.yaml.backup /var/snap/sysmanage/common/sysmanage.yaml; \
		sudo rm /tmp/sysmanage.yaml.backup; \
		echo "✓ Config restored"; \
	fi
	@echo ""
	@echo "✓ Snap installed successfully!"
	@echo ""
	@echo "Configuration:"
	@echo "  The snap uses strict confinement and stores data in:"
	@echo "    Config: /var/snap/sysmanage/common/sysmanage.yaml"
	@echo "    Certs:  /var/snap/sysmanage/common/certs/"
	@echo "    Logs:   /var/snap/sysmanage/common/logs/"
	@echo ""
	@echo "  If this is a fresh install, a default config was created."
	@echo "  Edit it with: sudo nano /var/snap/sysmanage/common/sysmanage.yaml"
	@echo ""
	@echo "  Start service: sudo snap start sysmanage"
	@echo "  View logs: sudo snap logs sysmanage"
	@echo ""

snap-uninstall:
	@echo "Uninstalling sysmanage snap..."
	@sudo snap remove sysmanage || echo "Snap not installed or already removed"
	@echo "✓ Snap uninstalled"

# Development environment setup for Windows

# SBOM (Software Bill of Materials) generation target
sbom:
	@echo "=================================================="
	@echo "Generating Software Bill of Materials (CycloneDX)"
	@echo "=================================================="
	@echo ""
	@echo "Creating SBOM output directory..."
	@mkdir -p sbom
	@echo "✓ Directory created: ./sbom/"
	@echo ""
	@echo "Generating the Python SBOM from requirements-lock.txt (the exact"
	@echo "runtime versions; cyclonedx-bom pinned with hashes, own venv)..."
	@$(PYTHON3) scripts/make_sbom.py requirements-lock.txt sbom/backend-sbom.json
	@echo "✓ Python SBOM generated: sbom/backend-sbom.json"
	@echo ""
	@if [ "$(FRONTEND_PREBUILT)" = "1" ]; then \
		if [ ! -s sbom/frontend-sbom.json ]; then \
			echo "ERROR: FRONTEND_PREBUILT=1 but sbom/frontend-sbom.json is missing."; \
			echo "To fix it:"; \
			echo "  1. Put the release's release-frontend-build artifact in place (it carries the SBOM), or"; \
			echo "  2. Run make sbom without FRONTEND_PREBUILT=1 to generate it here."; \
			exit 1; \
		fi; \
		echo "✓ Node.js SBOM: the prebuilt sbom/frontend-sbom.json (FRONTEND_PREBUILT=1)"; \
	else \
		echo "Generating Node.js SBOM from frontend/package.json..."; \
		cd frontend && npx --no-install cyclonedx-npm \
			--output-format JSON \
			--output-file ../sbom/frontend-sbom.json \
			--ignore-npm-errors || exit 1; \
		echo "✓ Node.js SBOM generated: sbom/frontend-sbom.json"; \
	fi
	@echo ""
	@echo "=================================================="
	@echo "SBOM Generation Complete!"
	@echo "=================================================="
	@echo ""
	@echo "Generated files:"
	@ls -lh sbom/*.json
	@echo ""
	@echo "You can view these files with:"
	@echo "  cat sbom/backend-sbom.json | jq ."
	@echo "  cat sbom/frontend-sbom.json | jq ."
	@echo ""
	@echo "Or upload them to vulnerability scanning tools that support CycloneDX format."

# =============================================================================
# Deploy targets - Local build & publish infrastructure
# =============================================================================

# Version resolution: VERSION env var > git tag > fallback 0.1.0
# Usage: VERSION=1.2.3 make <target>

# Check deployment tool dependencies
deploy-check-deps:
	@echo "=================================================="
	@echo "Checking Deployment Tool Dependencies"
	@echo "=================================================="
	@echo ""
	@MISSING=0; \
	WARN=0; \
	OS_TYPE=$$(uname -s); \
	echo "Detected OS: $$OS_TYPE"; \
	echo ""; \
	\
	echo "=== All Platforms ==="; \
	echo ""; \
	echo "--- Version Detection ---"; \
	if command -v git >/dev/null 2>&1; then \
		echo "  [OK] git"; \
		TAG=$$(git describe --tags --abbrev=0 2>/dev/null || true); \
		if [ -n "$$TAG" ]; then \
			echo "  [OK] Git tag found: $$TAG"; \
		else \
			echo "  [WARN] No git tags found (set VERSION env var to override)"; \
			WARN=1; \
		fi; \
	else \
		echo "  [MISSING] git"; \
		MISSING=1; \
	fi; \
	echo ""; \
	\
	echo "--- Checksums ---"; \
	if command -v sha256sum >/dev/null 2>&1; then \
		echo "  [OK] sha256sum"; \
	elif command -v shasum >/dev/null 2>&1; then \
		echo "  [OK] shasum (will use shasum -a 256)"; \
	elif command -v sha256 >/dev/null 2>&1; then \
		echo "  [OK] sha256 (OpenBSD)"; \
	else \
		echo "  [MISSING] sha256sum / shasum / sha256"; \
		MISSING=1; \
	fi; \
	echo ""; \
	\
	echo "--- SBOM Generation ---"; \
	if $(PYTHON3) -c "import cyclonedx_py" 2>/dev/null; then \
		echo "  [OK] cyclonedx-bom (Python)"; \
	else \
		echo "  [MISSING] cyclonedx-bom"; \
		echo "  Install: pip3 install cyclonedx-bom"; \
		MISSING=1; \
	fi; \
	echo ""; \
	\
	echo "--- Docs Repository ---"; \
	DOCS_REPO="$${DOCS_REPO:-$(HOME)/dev/sysmanage-docs}"; \
	if [ -d "$$DOCS_REPO" ]; then \
		echo "  [OK] sysmanage-docs found at $$DOCS_REPO"; \
	else \
		echo "  [MISSING] sysmanage-docs not found at $$DOCS_REPO"; \
		echo "  Clone it or set DOCS_REPO env var to the correct path"; \
		MISSING=1; \
	fi; \
	echo ""; \
	\
	if [ "$$OS_TYPE" = "Linux" ]; then \
		echo "=== Linux Deploy Targets ==="; \
		echo ""; \
		\
		echo "--- Launchpad PPA (Ubuntu source packages) ---"; \
		for cmd in dch debuild debsign dput gpg; do \
			if command -v $$cmd >/dev/null 2>&1; then \
				echo "  [OK] $$cmd"; \
			else \
				echo "  [MISSING] $$cmd"; \
				MISSING=1; \
			fi; \
		done; \
		if ! command -v dch >/dev/null 2>&1 || ! command -v debuild >/dev/null 2>&1; then \
			echo "  Install: sudo apt-get install -y devscripts debhelper dh-python python3-all python3-setuptools dput-ng gnupg"; \
		fi; \
		if command -v gpg >/dev/null 2>&1; then \
			GPG_KEY=$$(gpg --list-secret-keys --keyid-format LONG 2>/dev/null | grep sec | head -1); \
			if [ -n "$$GPG_KEY" ]; then \
				echo "  [OK] GPG signing key found"; \
			else \
				echo "  [WARN] No GPG signing key found (needed for Launchpad uploads)"; \
				echo "  Import a key or set LAUNCHPAD_GPG_KEY env var"; \
				WARN=1; \
			fi; \
		fi; \
		echo ""; \
		\
		echo "--- OBS (openSUSE Build Service) ---"; \
		if command -v osc >/dev/null 2>&1; then \
			echo "  [OK] osc"; \
		else \
			echo "  [MISSING] osc"; \
			echo "  Install: sudo apt-get install -y osc"; \
			MISSING=1; \
		fi; \
		if [ -f "$$HOME/.config/osc/oscrc" ]; then \
			echo "  [OK] OBS credentials (~/.config/osc/oscrc)"; \
		elif [ -n "$$OBS_USERNAME" ] && [ -n "$$OBS_PASSWORD" ]; then \
			echo "  [OK] OBS credentials (OBS_USERNAME + OBS_PASSWORD env vars)"; \
		else \
			echo "  [WARN] No OBS credentials found"; \
			echo "  Configure ~/.config/osc/oscrc or set OBS_USERNAME + OBS_PASSWORD env vars"; \
			WARN=1; \
		fi; \
		echo ""; \
		\
		echo "--- COPR (Fedora Community Build Service) ---"; \
		for cmd in copr-cli rpmbuild; do \
			if command -v $$cmd >/dev/null 2>&1; then \
				echo "  [OK] $$cmd"; \
			else \
				echo "  [MISSING] $$cmd"; \
				MISSING=1; \
			fi; \
		done; \
		if ! command -v copr-cli >/dev/null 2>&1; then \
			echo "  Install: pip3 install copr-cli"; \
		fi; \
		if ! command -v rpmbuild >/dev/null 2>&1; then \
			echo "  Install: sudo apt-get install -y rpm || sudo dnf install -y rpm-build"; \
		fi; \
		if [ -f "$$HOME/.config/copr" ]; then \
			echo "  [OK] COPR credentials (~/.config/copr)"; \
		elif [ -n "$$COPR_LOGIN" ] && [ -n "$$COPR_API_TOKEN" ] && [ -n "$$COPR_USERNAME" ]; then \
			echo "  [OK] COPR credentials (COPR_LOGIN + COPR_API_TOKEN + COPR_USERNAME env vars)"; \
		else \
			echo "  [WARN] No COPR credentials found"; \
			echo "  Configure ~/.config/copr or set COPR_LOGIN + COPR_API_TOKEN + COPR_USERNAME env vars"; \
			WARN=1; \
		fi; \
		echo ""; \
		\
		echo "--- Snap Store ---"; \
		if command -v snapcraft >/dev/null 2>&1; then \
			echo "  [OK] snapcraft"; \
			if snapcraft whoami >/dev/null 2>&1; then \
				echo "  [OK] Snap Store login active"; \
			else \
				echo "  [WARN] Not logged in to Snap Store"; \
				echo "  Run: snapcraft login"; \
				WARN=1; \
			fi; \
		else \
			echo "  [MISSING] snapcraft"; \
			echo "  Install: sudo snap install snapcraft --classic"; \
			MISSING=1; \
		fi; \
		echo ""; \
		\
		echo "--- Docs Repo Metadata Tools ---"; \
		for cmd in dpkg-scanpackages createrepo_c apt-ftparchive; do \
			if command -v $$cmd >/dev/null 2>&1; then \
				echo "  [OK] $$cmd"; \
			else \
				echo "  [MISSING] $$cmd"; \
				MISSING=1; \
			fi; \
		done; \
		if ! command -v dpkg-scanpackages >/dev/null 2>&1; then \
			echo "  Install: sudo apt-get install -y dpkg-dev"; \
		fi; \
		if ! command -v createrepo_c >/dev/null 2>&1; then \
			echo "  Install: sudo apt-get install -y createrepo-c || sudo dnf install -y createrepo_c"; \
		fi; \
		echo ""; \
		\
		echo "--- Docker (Alpine package builds) ---"; \
		if command -v docker >/dev/null 2>&1; then \
			echo "  [OK] docker"; \
			if docker info >/dev/null 2>&1; then \
				echo "  [OK] Docker daemon accessible"; \
			else \
				echo "  [WARN] Docker installed but daemon not accessible"; \
				echo "  Ensure Docker is running and your user is in the docker group"; \
				WARN=1; \
			fi; \
		else \
			echo "  [MISSING] docker (optional - needed for installer-alpine)"; \
			echo "  Install from: https://docs.docker.com/engine/install/"; \
		fi; \
		echo ""; \
	\
	elif [ "$$OS_TYPE" = "Darwin" ]; then \
		echo "=== macOS Packaging Tools ==="; \
		echo ""; \
		for cmd in pkgbuild productbuild; do \
			if command -v $$cmd >/dev/null 2>&1; then \
				echo "  [OK] $$cmd"; \
			else \
				echo "  [MISSING] $$cmd"; \
				echo "  Install: xcode-select --install"; \
				MISSING=1; \
			fi; \
		done; \
		echo ""; \
		echo "(Launchpad, OBS, COPR, Snap targets are Linux-only -- skipped)"; \
		echo ""; \
	\
	elif echo "$$OS_TYPE" | grep -qE "^(MINGW|MSYS)"; then \
		echo "=== Windows Packaging Tools ==="; \
		echo ""; \
		if command -v powershell >/dev/null 2>&1 || command -v powershell.exe >/dev/null 2>&1; then \
			echo "  [OK] PowerShell"; \
		else \
			echo "  [MISSING] PowerShell"; \
			MISSING=1; \
		fi; \
		if command -v wix >/dev/null 2>&1 || command -v dotnet >/dev/null 2>&1; then \
			echo "  [OK] WiX Toolset / .NET SDK"; \
		else \
			echo "  [WARN] WiX Toolset v4 not detected"; \
			echo "  Install: dotnet tool install --global wix"; \
			WARN=1; \
		fi; \
		echo ""; \
		echo "(Launchpad, OBS, COPR, Snap targets are Linux-only -- skipped)"; \
		echo ""; \
	\
	elif [ "$$OS_TYPE" = "FreeBSD" ]; then \
		echo "=== FreeBSD Packaging Tools ==="; \
		echo ""; \
		if command -v pkg >/dev/null 2>&1; then \
			echo "  [OK] pkg"; \
		else \
			echo "  [MISSING] pkg"; \
			MISSING=1; \
		fi; \
		echo ""; \
		echo "(Launchpad, OBS, COPR, Snap targets are Linux-only -- skipped)"; \
		echo ""; \
	\
	elif [ "$$OS_TYPE" = "NetBSD" ]; then \
		echo "=== NetBSD Packaging Tools ==="; \
		echo ""; \
		if command -v pkg_create >/dev/null 2>&1; then \
			echo "  [OK] pkg_create"; \
		else \
			echo "  [MISSING] pkg_create"; \
			MISSING=1; \
		fi; \
		echo ""; \
		echo "(Launchpad, OBS, COPR, Snap targets are Linux-only -- skipped)"; \
		echo ""; \
	\
	elif [ "$$OS_TYPE" = "OpenBSD" ]; then \
		echo "=== OpenBSD Packaging Tools ==="; \
		echo ""; \
		if command -v tar >/dev/null 2>&1; then \
			echo "  [OK] tar (for port tarball creation)"; \
		else \
			echo "  [MISSING] tar"; \
			MISSING=1; \
		fi; \
		echo ""; \
		echo "(Launchpad, OBS, COPR, Snap targets are Linux-only -- skipped)"; \
		echo ""; \
	\
	else \
		echo "=== Unknown Platform: $$OS_TYPE ==="; \
		echo ""; \
		echo "  No platform-specific checks available."; \
		echo ""; \
	fi; \
	\
	echo "=========================================="; \
	echo "Summary"; \
	echo "=========================================="; \
	echo ""; \
	if [ $$MISSING -eq 0 ] && [ $$WARN -eq 0 ]; then \
		echo "All deployment tools and credentials are configured."; \
	elif [ $$MISSING -eq 0 ]; then \
		echo "All required tools are installed."; \
		echo "Some credentials/config may need attention (see [WARN] items above)."; \
	else \
		echo "Some required tools are missing (see [MISSING] items above)."; \
		if [ $$WARN -ne 0 ]; then \
			echo "Some credentials/config may also need attention (see [WARN] items)."; \
		fi; \
	fi

# Generate SHA256 checksums for all packages in installer/dist/
checksums:
	@echo "=================================================="
	@echo "Generating SHA256 Checksums"
	@echo "=================================================="
	@echo ""
	@if [ ! -d installer/dist ] || [ -z "$$(ls -A installer/dist/ 2>/dev/null)" ]; then \
		echo "ERROR: No packages found in installer/dist/"; \
		echo "Run a package build target first (e.g., make installer-deb)"; \
		exit 1; \
	fi
	@set -e; \
	cd installer/dist; \
	if command -v sha256sum >/dev/null 2>&1; then \
		SHA256CMD="sha256sum"; \
	elif command -v shasum >/dev/null 2>&1; then \
		SHA256CMD="shasum -a 256"; \
	elif command -v sha256 >/dev/null 2>&1; then \
		SHA256CMD="sha256 -r"; \
	else \
		echo "ERROR: No SHA256 tool found (sha256sum, shasum, or sha256)"; \
		exit 1; \
	fi; \
	COUNT=0; \
	for f in *; do \
		[ -f "$$f" ] || continue; \
		case "$$f" in \
			*.sha256) continue ;; \
			*) \
				$$SHA256CMD "$$f" > "$$f.sha256"; \
				echo "  $$f.sha256"; \
				COUNT=$$((COUNT + 1)); \
				;; \
		esac; \
	done; \
	echo ""; \
	echo "Generated $$COUNT checksum files in installer/dist/"

# Generate release notes markdown
release-notes:
	@echo "=================================================="
	@echo "Generating Release Notes"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	mkdir -p installer/dist; \
	NOTES="installer/dist/release-notes-$$VERSION.md"; \
	echo "# SysManage Server v$$VERSION Release Notes" > "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "Release date: $$(date -u +%Y-%m-%d)" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "## Installation" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "### Ubuntu/Debian (APT)" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "# Add the PPA" >> "$$NOTES"; \
	echo "sudo add-apt-repository ppa:bceverly/sysmanage" >> "$$NOTES"; \
	echo "sudo apt update" >> "$$NOTES"; \
	echo "sudo apt install sysmanage" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "### Fedora/RHEL/CentOS (COPR)" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "sudo dnf copr enable bceverly/sysmanage" >> "$$NOTES"; \
	echo "sudo dnf install sysmanage" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "### openSUSE (OBS)" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "# Add the OBS repository for your distribution" >> "$$NOTES"; \
	echo "sudo zypper install sysmanage" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "### Snap" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "sudo snap install sysmanage" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "### macOS" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "# Download the .pkg installer from the releases page" >> "$$NOTES"; \
	echo "sudo installer -pkg sysmanage-$$VERSION-macos.pkg -target /" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "## Verify Downloads" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "SHA256 checksums are provided for all packages. Verify with:" >> "$$NOTES"; \
	echo '```bash' >> "$$NOTES"; \
	echo "sha256sum -c <package-file>.sha256" >> "$$NOTES"; \
	echo '```' >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "## Software Bill of Materials" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "SBOM files in CycloneDX JSON format are available:" >> "$$NOTES"; \
	echo "- \`backend-sbom.json\` - Python backend dependencies" >> "$$NOTES"; \
	echo "- \`frontend-sbom.json\` - Node.js frontend dependencies" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "## Packages" >> "$$NOTES"; \
	echo "" >> "$$NOTES"; \
	echo "| Platform | Package |" >> "$$NOTES"; \
	echo "|----------|---------|" >> "$$NOTES"; \
	if [ -d installer/dist ]; then \
		for f in installer/dist/*; do \
			case "$$f" in \
				*.sha256|*.md) continue ;; \
				*) echo "| $$(basename $$f | sed 's/.*\.//' | tr '[:lower:]' '[:upper:]') | \`$$(basename $$f)\` |" >> "$$NOTES" ;; \
			esac; \
		done; \
	fi; \
	echo "" >> "$$NOTES"; \
	echo "Generated: $$NOTES"

# Deploy to Launchpad PPA
# Usage: LAUNCHPAD_RELEASES="noble jammy" make deploy-launchpad
# Default releases: resolute noble jammy
deploy-launchpad:
	@echo "=================================================="
	@echo "Deploy to Launchpad PPA"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	\
	RELEASES="$${LAUNCHPAD_RELEASES:-resolute noble jammy}"; \
	echo "Target releases: $$RELEASES"; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	for cmd in dch debuild debsign dput gpg; do \
		command -v $$cmd >/dev/null 2>&1 || { \
			echo "ERROR: $$cmd not found."; \
			echo "Install with: sudo apt-get install -y devscripts debhelper dh-python python3-all python3-setuptools dput-ng gnupg"; \
			exit 1; \
		}; \
	done; \
	echo "Build tools available"; \
	\
	GPG_KEY_ID="$${LAUNCHPAD_GPG_KEY:-}"; \
	if [ -z "$$GPG_KEY_ID" ]; then \
		GPG_KEY_ID=$$(gpg --list-secret-keys --keyid-format LONG 2>/dev/null | grep sec | awk '{print $$2}' | cut -d'/' -f2 | head -1); \
	fi; \
	if [ -z "$$GPG_KEY_ID" ]; then \
		echo "ERROR: No GPG key found."; \
		echo "Either import a GPG key to ~/.gnupg/ or set LAUNCHPAD_GPG_KEY env var"; \
		exit 1; \
	fi; \
	echo "Using GPG key: $$GPG_KEY_ID"; \
	echo ""; \
	\
	echo "Pre-warming GPG agent (you may be prompted for your passphrase)..."; \
	export GPG_TTY=$$(tty); \
	echo "test" | gpg --local-user "$$GPG_KEY_ID" --sign --armor -o /dev/null || \
	{ echo "ERROR: GPG signing failed. Please unlock your key first with:"; \
	  echo "  export GPG_TTY=\$$(tty) && gpg --sign --armor /dev/null"; \
	  exit 1; }; \
	echo "GPG agent ready"; \
	echo ""; \
	\
	if dput --version 2>&1 | grep -q "dput-ng"; then \
		mkdir -p ~/.dput.d/profiles; \
		printf '{\n  "fqdn": "ppa.launchpad.net",\n  "incoming": "~bceverly/ubuntu/sysmanage",\n  "method": "ftp",\n  "allow_unsigned_uploads": false\n}\n' > ~/.dput.d/profiles/launchpad.json; \
	else \
		if ! grep -q '^\[launchpad\]' ~/.dput.cf 2>/dev/null; then \
			printf '\n[launchpad]\nfqdn = ppa.launchpad.net\nmethod = ftp\nincoming = ~bceverly/ubuntu/sysmanage/\nlogin = anonymous\nallow_unsigned_uploads = 0\n' >> ~/.dput.cf; \
		fi; \
	fi; \
	echo "Configured dput for Launchpad PPA"; \
	echo ""; \
	\
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	\
	echo "Building frontend..."; \
	$(call frontend_build,npm ci --legacy-peer-deps && npm run build); \
	echo "Frontend build complete"; \
	\
	echo "Generating SBOM files..."; \
	$(MAKE) sbom; \
	echo ""; \
	\
	export DEBFULLNAME="Bryan Everly"; \
	export DEBEMAIL="bryan@theeverlys.com"; \
	\
	for RELEASE in $$RELEASES; do \
		echo "=========================================="; \
		echo "Building source package for Ubuntu $$RELEASE"; \
		echo "Version: $$VERSION"; \
		echo "=========================================="; \
		\
		WORK_DIR="/tmp/sysmanage-$$RELEASE"; \
		rm -rf "$$WORK_DIR"; \
		mkdir -p "$$WORK_DIR"; \
		\
		rsync -a --exclude 'node_modules' --exclude '.git' --exclude '.venv' . "$$WORK_DIR/"; \
		cd "$$WORK_DIR"; \
		\
		if [ -d "installer/ubuntu/debian" ]; then \
			cp -r installer/ubuntu/debian .; \
		else \
			echo "Error: debian directory not found at installer/ubuntu/debian"; \
			exit 1; \
		fi; \
		\
		dch -v "$${VERSION}+ppa1~$${RELEASE}1" -D "$$RELEASE" "New upstream release $${VERSION}"; \
		\
		debuild -S -sa -us -uc -d; \
		\
		cd ..; \
		\
		if [ -n "$$LAUNCHPAD_GPG_PASSPHRASE" ]; then \
			echo "$$LAUNCHPAD_GPG_PASSPHRASE" > "/tmp/gpg-passphrase-$$RELEASE"; \
			debsign --re-sign -p"gpg --batch --yes --passphrase-file /tmp/gpg-passphrase-$$RELEASE" \
				-k"$$GPG_KEY_ID" "sysmanage_$${VERSION}+ppa1~$${RELEASE}1_source.changes"; \
			rm -f "/tmp/gpg-passphrase-$$RELEASE"; \
		else \
			debsign --re-sign -k"$$GPG_KEY_ID" "sysmanage_$${VERSION}+ppa1~$${RELEASE}1_source.changes"; \
		fi; \
		\
		dput launchpad "sysmanage_$${VERSION}+ppa1~$${RELEASE}1_source.changes"; \
		\
		echo "Uploaded to Launchpad PPA for $$RELEASE"; \
		echo ""; \
		\
		cd "$(CURDIR)"; \
	done; \
	\
	echo "=========================================="; \
	echo "All Launchpad uploads complete!"; \
	echo "=========================================="; \
	echo ""; \
	echo "View build status at:"; \
	echo "  https://launchpad.net/~bceverly/+archive/ubuntu/sysmanage"

# Deploy to openSUSE Build Service
deploy-obs:
	@echo "=================================================="
	@echo "Deploy to openSUSE Build Service (OBS)"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	command -v osc >/dev/null 2>&1 || { \
		echo "ERROR: osc not found."; \
		echo "Install with: sudo apt-get install -y osc"; \
		exit 1; \
	}; \
	echo "osc available"; \
	\
	OBS_USER="$${OBS_USERNAME:-}"; \
	if [ -z "$$OBS_USER" ] && [ -f ~/.config/osc/oscrc ]; then \
		OBS_USER=$$(grep "^user" ~/.config/osc/oscrc 2>/dev/null | head -1 | sed 's/^user[[:space:]]*=[[:space:]]*//');\
	fi; \
	if [ -z "$$OBS_USER" ]; then \
		echo "ERROR: OBS credentials not configured."; \
		echo "Either configure ~/.config/osc/oscrc or set OBS_USERNAME and OBS_PASSWORD env vars"; \
		exit 1; \
	fi; \
	\
	if [ -n "$$OBS_USERNAME" ] && [ -n "$$OBS_PASSWORD" ]; then \
		mkdir -p ~/.config/osc; \
		printf '[general]\napiurl = https://api.opensuse.org\n\n[https://api.opensuse.org]\nuser = %s\npass = %s\n' "$$OBS_USERNAME" "$$OBS_PASSWORD" > ~/.config/osc/oscrc; \
		chmod 600 ~/.config/osc/oscrc; \
		echo "OBS credentials configured from env vars"; \
	fi; \
	echo "OBS user: $$OBS_USER"; \
	echo ""; \
	\
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	\
	echo "Building frontend..."; \
	$(call frontend_build,npm ci --legacy-peer-deps && npm run build); \
	if [ ! -d "frontend/dist" ]; then \
		echo "ERROR: frontend/dist directory does not exist!"; \
		exit 1; \
	fi; \
	echo "Frontend build complete"; \
	echo ""; \
	\
	OBS_DIR="/tmp/obs-sysmanage"; \
	rm -rf "$$OBS_DIR"; \
	mkdir -p "$$OBS_DIR"; \
	cd "$$OBS_DIR"; \
	\
	echo "Checking out OBS package home:$$OBS_USER/sysmanage"; \
	osc checkout "home:$$OBS_USER/sysmanage"; \
	cd "home:$$OBS_USER/sysmanage"; \
	\
	WORKSPACE="$(CURDIR)"; \
	\
	echo "Copying spec file..."; \
	cp "$$WORKSPACE/installer/opensuse/sysmanage.spec" .; \
	if [ -f "$$WORKSPACE/installer/opensuse/sysmanage-rpmlintrc" ]; then \
		cp "$$WORKSPACE/installer/opensuse/sysmanage-rpmlintrc" .; \
	fi; \
	\
	sed -i "s/^Version:.*/Version:        $$VERSION/" sysmanage.spec; \
	\
	echo "Creating source tarball..."; \
	TAR_NAME="sysmanage-$$VERSION"; \
	mkdir -p "/tmp/$$TAR_NAME"; \
	cp -r "$$WORKSPACE/backend" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/alembic" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/alembic.ini" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/config" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/scripts" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/canary" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-prod.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-lock.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-lock-pip.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/README.md" "/tmp/$$TAR_NAME/" || touch "/tmp/$$TAR_NAME/README.md"; \
	cp "$$WORKSPACE/LICENSE" "/tmp/$$TAR_NAME/" || touch "/tmp/$$TAR_NAME/LICENSE"; \
	mkdir -p "/tmp/$$TAR_NAME/frontend"; \
	cp -r "$$WORKSPACE/frontend/dist" "/tmp/$$TAR_NAME/frontend/"; \
	cp -r "$$WORKSPACE/frontend/public" "/tmp/$$TAR_NAME/frontend/"; \
	cp "$$WORKSPACE/frontend/package.json" "/tmp/$$TAR_NAME/frontend/" || true; \
	mkdir -p "/tmp/$$TAR_NAME/installer/opensuse"; \
	cp "$$WORKSPACE/installer/opensuse/"*.service "/tmp/$$TAR_NAME/installer/opensuse/" || true; \
	cp "$$WORKSPACE/installer/opensuse/"*.sudoers "/tmp/$$TAR_NAME/installer/opensuse/" || true; \
	cp "$$WORKSPACE/installer/opensuse/"*.example "/tmp/$$TAR_NAME/installer/opensuse/" || true; \
	cp "$$WORKSPACE/installer/opensuse/sysmanage-nginx.conf" "/tmp/$$TAR_NAME/installer/opensuse/" || true; \
		mkdir -p "/tmp/$$TAR_NAME/installer/airgap-bundle"; \
		cp "$$WORKSPACE/installer/airgap-bundle/install.sh" "/tmp/$$TAR_NAME/installer/airgap-bundle/" || true; \
	mkdir -p "/tmp/$$TAR_NAME/installer/openbao"; \
	cp "$$WORKSPACE/installer/openbao/openbao.hcl" "$$WORKSPACE/installer/openbao/install-openbao-linux.sh" "$$WORKSPACE/installer/openbao/sysmanage-openbao-init.service" "/tmp/$$TAR_NAME/installer/openbao/"; \
	mkdir -p "/tmp/$$TAR_NAME/installer/python"; \
	cp "$$WORKSPACE/installer/python/install-python-linux.sh" "/tmp/$$TAR_NAME/installer/python/"; \
	mkdir -p "/tmp/$$TAR_NAME/installer/restart-helper"; \
	cp "$$WORKSPACE"/installer/restart-helper/* "/tmp/$$TAR_NAME/installer/restart-helper/"; \
	cd /tmp; \
	tar czf "sysmanage-$$VERSION.tar.gz" "$$TAR_NAME/"; \
	echo "Created source tarball: sysmanage-$$VERSION.tar.gz"; \
	\
	echo "Creating vendor tarball (Python 3.11 wheels)..."; \
	rm -rf /tmp/vendor; \
	mkdir -p /tmp/vendor; \
	echo "Downloading pip wheel (needed to upgrade old pip in build chroot)..."; \
	: "Hash-pinned (ROADMAP 28.28), as deploy-obs in build-and-release.yml:"; \
	: "pip from requirements-lock-pip.txt, requirements-lock.txt's wheels for"; \
	: "3.11, 3.12 (the pinned Python, ROADMAP 28.18) and 3.13 on both"; \
	: "processors, every file then held to both its digests."; \
	pip3 download --require-hashes -r "$$WORKSPACE/requirements-lock-pip.txt" -d /tmp/vendor --only-binary=:all:; \
	for PYV in 311 312 313; do \
		for ARCH in x86_64 aarch64; do \
			pip3 download --require-hashes -r "$$WORKSPACE/requirements-lock.txt" -d /tmp/vendor \
				--python-version "$$PYV" \
				--platform "manylinux2014_$$ARCH" \
				--platform "manylinux_2_17_$$ARCH" \
				--platform "manylinux_2_24_$$ARCH" \
				--platform "manylinux_2_28_$$ARCH" \
				--only-binary=:all: || exit 1; \
		done; \
	done; \
	python3 -I "$$WORKSPACE/scripts/requirements_lock.py" verify /tmp/vendor "$$WORKSPACE/requirements-lock.txt" "$$WORKSPACE/requirements-lock-pip.txt" || exit 1; \
	for ARCH in x86_64 aarch64; do \
		sh "$$WORKSPACE/installer/python/install-python-linux.sh" --fetch-archive /tmp/vendor/python --arch $$ARCH; \
	done; \
	cd /tmp; \
	tar czf "sysmanage-vendor-$$VERSION.tar.gz" vendor/; \
	echo "Created vendor tarball: sysmanage-vendor-$$VERSION.tar.gz"; \
	\
	cp "sysmanage-$$VERSION.tar.gz" "$$OBS_DIR/home:$$OBS_USER/sysmanage/"; \
	cp "sysmanage-vendor-$$VERSION.tar.gz" "$$OBS_DIR/home:$$OBS_USER/sysmanage/"; \
	\
	cd "$$OBS_DIR/home:$$OBS_USER/sysmanage"; \
	osc remove *.tar.gz 2>/dev/null || true; \
	osc add "sysmanage-$$VERSION.tar.gz"; \
	osc add "sysmanage-vendor-$$VERSION.tar.gz"; \
	osc add sysmanage.spec 2>/dev/null || true; \
	if [ -f sysmanage-rpmlintrc ]; then \
		osc add sysmanage-rpmlintrc 2>/dev/null || true; \
	fi; \
	\
	echo "Committing to OBS..."; \
	osc commit -m "Release version $$VERSION"; \
	\
	echo ""; \
	echo "=========================================="; \
	echo "Uploaded version $$VERSION to OBS"; \
	echo "=========================================="; \
	echo ""; \
	echo "View build status at:"; \
	echo "  https://build.opensuse.org/package/show/home:$$OBS_USER/sysmanage"

# Deploy to Fedora Copr
deploy-copr:
	@echo "=================================================="
	@echo "Deploy to Fedora Copr"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	for cmd in copr-cli rpmbuild; do \
		command -v $$cmd >/dev/null 2>&1 || { \
			echo "ERROR: $$cmd not found."; \
			if [ "$$cmd" = "copr-cli" ]; then \
				echo "Install with: pip3 install copr-cli"; \
			else \
				echo "Install with: sudo apt-get install -y rpm || sudo dnf install -y rpm-build"; \
			fi; \
			exit 1; \
		}; \
	done; \
	echo "Build tools available"; \
	\
	COPR_USER="$${COPR_USERNAME:-}"; \
	if [ -z "$$COPR_USER" ] && [ -f ~/.config/copr ]; then \
		COPR_USER=$$(grep "^username" ~/.config/copr 2>/dev/null | head -1 | awk '{print $$3}'); \
	fi; \
	if [ -z "$$COPR_USER" ]; then \
		echo "ERROR: Copr credentials not configured."; \
		echo "Either configure ~/.config/copr or set COPR_LOGIN, COPR_API_TOKEN, and COPR_USERNAME env vars"; \
		exit 1; \
	fi; \
	\
	if [ -n "$$COPR_LOGIN" ] && [ -n "$$COPR_API_TOKEN" ] && [ -n "$$COPR_USERNAME" ]; then \
		mkdir -p ~/.config; \
		printf '[copr-cli]\nlogin = %s\nusername = %s\ntoken = %s\ncopr_url = https://copr.fedorainfracloud.org\n' "$$COPR_LOGIN" "$$COPR_USERNAME" "$$COPR_API_TOKEN" > ~/.config/copr; \
		chmod 600 ~/.config/copr; \
		echo "Copr credentials configured from env vars"; \
	fi; \
	echo "Copr user: $$COPR_USER"; \
	echo ""; \
	\
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	\
	echo "Building frontend..."; \
	$(call frontend_build,npm ci --legacy-peer-deps && npm run build); \
	echo "Frontend build complete"; \
	echo ""; \
	\
	WORKSPACE="$(CURDIR)"; \
	\
	echo "Creating source tarball..."; \
	TAR_NAME="sysmanage-$$VERSION"; \
	rm -rf "/tmp/$$TAR_NAME"; \
	mkdir -p "/tmp/$$TAR_NAME"; \
	cp -r "$$WORKSPACE/backend" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/alembic" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/alembic.ini" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-prod.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-lock.txt" "/tmp/$$TAR_NAME/"; \
	cp "$$WORKSPACE/requirements-lock-pip.txt" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/config" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/scripts" "/tmp/$$TAR_NAME/"; \
	cp -r "$$WORKSPACE/canary" "/tmp/$$TAR_NAME/"; \
	mkdir -p "/tmp/$$TAR_NAME/frontend"; \
	cp -r "$$WORKSPACE/frontend/dist" "/tmp/$$TAR_NAME/frontend/"; \
	cp -r "$$WORKSPACE/frontend/public" "/tmp/$$TAR_NAME/frontend/"; \
	mkdir -p "/tmp/$$TAR_NAME/installer/centos"; \
	cp "$$WORKSPACE/installer/centos/"*.service "/tmp/$$TAR_NAME/installer/centos/" 2>/dev/null || true; \
	cp "$$WORKSPACE/installer/centos/"*.conf "/tmp/$$TAR_NAME/installer/centos/" 2>/dev/null || true; \
	cp "$$WORKSPACE/installer/centos/"*.example "/tmp/$$TAR_NAME/installer/centos/" 2>/dev/null || true; \
		mkdir -p "/tmp/$$TAR_NAME/installer/airgap-bundle"; \
		cp "$$WORKSPACE/installer/airgap-bundle/install.sh" "/tmp/$$TAR_NAME/installer/airgap-bundle/" 2>/dev/null || true; \
	mkdir -p "/tmp/$$TAR_NAME/installer/openbao"; \
	cp "$$WORKSPACE/installer/openbao/openbao.hcl" "$$WORKSPACE/installer/openbao/install-openbao-linux.sh" "$$WORKSPACE/installer/openbao/sysmanage-openbao-init.service" "/tmp/$$TAR_NAME/installer/openbao/"; \
	mkdir -p "/tmp/$$TAR_NAME/installer/python"; \
	cp "$$WORKSPACE/installer/python/install-python-linux.sh" "/tmp/$$TAR_NAME/installer/python/"; \
	mkdir -p "/tmp/$$TAR_NAME/installer/restart-helper"; \
	cp "$$WORKSPACE"/installer/restart-helper/* "/tmp/$$TAR_NAME/installer/restart-helper/"; \
	cp "$$WORKSPACE/README.md" "/tmp/$$TAR_NAME/" || touch "/tmp/$$TAR_NAME/README.md"; \
	cp "$$WORKSPACE/LICENSE" "/tmp/$$TAR_NAME/" || touch "/tmp/$$TAR_NAME/LICENSE"; \
	if [ -d "$$WORKSPACE/sbom" ]; then \
		cp -r "$$WORKSPACE/sbom" "/tmp/$$TAR_NAME/"; \
	fi; \
	cd /tmp; \
	tar czf "sysmanage-$$VERSION.tar.gz" "$$TAR_NAME/"; \
	echo "Created source tarball: sysmanage-$$VERSION.tar.gz"; \
	\
	echo "Creating vendor tarball (Python 3.11 + 3.12 + 3.13 wheels)..."; \
	rm -rf /tmp/vendor; \
	mkdir -p /tmp/vendor; \
	echo "Downloading pip wheel (needed to upgrade old pip in EPEL 8 build chroot)..."; \
	: "Hash-pinned (ROADMAP 28.28), as deploy-copr in build-and-release.yml:"; \
	: "pip from requirements-lock-pip.txt, requirements-lock.txt's wheels for"; \
	: "the chroots' Pythons on both processors, every file then held to both"; \
	: "its digests."; \
	pip3 download --require-hashes -r "$$WORKSPACE/requirements-lock-pip.txt" -d /tmp/vendor --only-binary=:all:; \
	for PYV in 3.11.11 3.12.11 3.13.1 3.14.0; do \
		for ARCH in x86_64 aarch64; do \
			echo "Downloading wheels for Python $$PYV $$ARCH..."; \
			pip3 download --require-hashes -r "$$WORKSPACE/requirements-lock.txt" -d /tmp/vendor \
				--python-version "$$PYV" \
				--platform "manylinux2014_$$ARCH" \
				--platform "manylinux_2_17_$$ARCH" \
				--platform "manylinux_2_24_$$ARCH" \
				--platform "manylinux_2_28_$$ARCH" \
				--only-binary=:all: || exit 1; \
		done; \
	done; \
	python3 -I "$$WORKSPACE/scripts/requirements_lock.py" verify /tmp/vendor "$$WORKSPACE/requirements-lock.txt" "$$WORKSPACE/requirements-lock-pip.txt" || exit 1; \
	echo "Total wheels: $$(ls -1 /tmp/vendor/*.whl 2>/dev/null | wc -l)"; \
	cd /tmp; \
	tar czf "sysmanage-vendor-$$VERSION.tar.gz" vendor/; \
	echo "Created vendor tarball: sysmanage-vendor-$$VERSION.tar.gz"; \
	\
	echo ""; \
	echo "Copying to rpmbuild directory..."; \
	mkdir -p ~/rpmbuild/SOURCES; \
	cp "/tmp/sysmanage-$$VERSION.tar.gz" ~/rpmbuild/SOURCES/; \
	cp "/tmp/sysmanage-vendor-$$VERSION.tar.gz" ~/rpmbuild/SOURCES/; \
	\
	echo "Creating SRPM..."; \
	cp "$$WORKSPACE/installer/centos/sysmanage.spec" ~/rpmbuild/SOURCES/; \
	cd ~/rpmbuild/SOURCES; \
	sed -i "s/^Version:.*/Version:        $$VERSION/" sysmanage.spec; \
	rpmbuild -bs sysmanage.spec --define "_topdir $$HOME/rpmbuild" --define "_rpmformat 4"; \
	\
	SRPM=$$(find ~/rpmbuild/SRPMS -name "sysmanage-*.src.rpm" | head -1); \
	echo "Created SRPM: $$SRPM"; \
	\
	echo ""; \
	echo "Uploading SRPM to Copr..."; \
	copr-cli build "$$COPR_USER/sysmanage" "$$SRPM"; \
	\
	echo ""; \
	echo "=========================================="; \
	echo "Uploaded version $$VERSION to Copr"; \
	echo "=========================================="; \
	echo ""; \
	echo "View build status at:"; \
	echo "  https://copr.fedorainfracloud.org/coprs/$$COPR_USER/sysmanage/builds/"

# Deploy snap to Snap Store
deploy-snap:
	@echo "=================================================="
	@echo "Deploy Snap to Snap Store"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	command -v snapcraft >/dev/null 2>&1 || { \
		echo "ERROR: snapcraft not found."; \
		echo "Install with: sudo snap install snapcraft --classic"; \
		exit 1; \
	}; \
	\
	echo "Generating requirements-prod.txt..."; \
	$(PYTHON3) scripts/update-requirements-prod.py; \
	\
	echo "Preparing snapcraft files..."; \
	cp installer/snap/snapcraft.yaml .; \
	sed -i "s/^version: git$$/version: $$VERSION/" snapcraft.yaml; \
	mkdir -p snap/gui; \
	cp installer/snap/gui/icon.svg snap/gui/icon.svg; \
	\
	echo "Building snap package..."; \
	snapcraft pack --verbose; \
	\
	SNAP_FILE=$$(ls -t *.snap 2>/dev/null | head -1); \
	if [ -z "$$SNAP_FILE" ]; then \
		echo "ERROR: No snap file produced"; \
		exit 1; \
	fi; \
	echo "Built snap: $$SNAP_FILE"; \
	\
	echo ""; \
	echo "Uploading to Snap Store (stable channel)..."; \
	snapcraft upload --release=stable "$$SNAP_FILE"; \
	\
	echo ""; \
	echo "=========================================="; \
	echo "Published to Snap Store"; \
	echo "=========================================="; \
	echo ""; \
	echo "Install with: sudo snap install sysmanage"; \
	echo "View at: https://snapcraft.io/sysmanage"

# Stage packages into local sysmanage-docs repo (incremental/additive)
# Usage: DOCS_REPO=/path/to/sysmanage-docs make deploy-docs-repo
deploy-docs-repo:
	@echo "=================================================="
	@echo "Stage Packages to sysmanage-docs Repository"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	DOCS_REPO="$${DOCS_REPO:-$(HOME)/dev/sysmanage-docs}"; \
	if [ ! -d "$$DOCS_REPO" ]; then \
		echo "ERROR: sysmanage-docs repo not found at $$DOCS_REPO"; \
		echo "Set DOCS_REPO env var to the correct path"; \
		exit 1; \
	fi; \
	echo "Docs repo: $$DOCS_REPO"; \
	echo ""; \
	\
	STAGED=""; \
	MISSING=""; \
	\
	echo "--- Staging DEB packages ---"; \
	DEB_FILES=$$(ls installer/dist/*.deb 2>/dev/null || true); \
	if [ -n "$$DEB_FILES" ]; then \
		DEB_DIR="$$DOCS_REPO/repo/server/deb/pool/main/$${VERSION}-1"; \
		mkdir -p "$$DEB_DIR"; \
		for f in $$DEB_FILES; do \
			cp "$$f" "$$DEB_DIR/"; \
			echo "  Staged: $$(basename $$f) -> $$DEB_DIR/"; \
		done; \
		STAGED="$$STAGED deb"; \
		if command -v dpkg-scanpackages >/dev/null 2>&1; then \
			echo "  Regenerating DEB metadata..."; \
			cd "$$DOCS_REPO/repo/server/deb"; \
			dpkg-scanpackages pool/main /dev/null > dists/stable/main/binary-amd64/Packages 2>/dev/null || true; \
			gzip -k -f dists/stable/main/binary-amd64/Packages 2>/dev/null || true; \
			if command -v apt-ftparchive >/dev/null 2>&1; then \
				cd dists/stable && apt-ftparchive release . > Release 2>/dev/null || true; \
				cd "$(CURDIR)"; \
			fi; \
			cd "$(CURDIR)"; \
			echo "  DEB metadata updated"; \
		fi; \
	else \
		echo "  No .deb packages found in installer/dist/"; \
		MISSING="$$MISSING deb"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging RPM packages (CentOS/RHEL) ---"; \
	RPM_CENTOS=$$(ls installer/dist/*.el*.rpm installer/dist/*centos*.rpm installer/dist/*fedora*.rpm 2>/dev/null || true); \
	if [ -n "$$RPM_CENTOS" ]; then \
		RPM_DIR="$$DOCS_REPO/repo/server/rpm/centos/$$VERSION"; \
		mkdir -p "$$RPM_DIR"; \
		for f in $$RPM_CENTOS; do \
			cp "$$f" "$$RPM_DIR/"; \
			echo "  Staged: $$(basename $$f) -> $$RPM_DIR/"; \
		done; \
		STAGED="$$STAGED rpm-centos"; \
		if command -v createrepo_c >/dev/null 2>&1; then \
			echo "  Regenerating RPM metadata..."; \
			cd "$$RPM_DIR" && createrepo_c . 2>/dev/null || true; \
			cd "$(CURDIR)"; \
			echo "  RPM metadata updated"; \
		fi; \
	else \
		echo "  No CentOS/RHEL RPM packages found"; \
		MISSING="$$MISSING rpm-centos"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging RPM packages (openSUSE) ---"; \
	RPM_SUSE=$$(ls installer/dist/*suse*.rpm installer/dist/*opensuse*.rpm 2>/dev/null || true); \
	if [ -n "$$RPM_SUSE" ]; then \
		RPM_DIR="$$DOCS_REPO/repo/server/rpm/opensuse/$$VERSION"; \
		mkdir -p "$$RPM_DIR"; \
		for f in $$RPM_SUSE; do \
			cp "$$f" "$$RPM_DIR/"; \
			echo "  Staged: $$(basename $$f) -> $$RPM_DIR/"; \
		done; \
		STAGED="$$STAGED rpm-opensuse"; \
	else \
		echo "  No openSUSE RPM packages found"; \
		MISSING="$$MISSING rpm-opensuse"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging macOS packages ---"; \
	PKG_FILES=$$(ls installer/dist/*.pkg 2>/dev/null || true); \
	if [ -n "$$PKG_FILES" ]; then \
		MAC_DIR="$$DOCS_REPO/repo/server/macos/$$VERSION"; \
		mkdir -p "$$MAC_DIR"; \
		for f in $$PKG_FILES; do \
			cp "$$f" "$$MAC_DIR/"; \
			if [ -f "$$f.sha256" ]; then cp "$$f.sha256" "$$MAC_DIR/"; fi; \
			echo "  Staged: $$(basename $$f) -> $$MAC_DIR/"; \
		done; \
		STAGED="$$STAGED macos"; \
	else \
		echo "  No .pkg packages found"; \
		MISSING="$$MISSING macos"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging Windows packages ---"; \
	MSI_FILES=$$(ls installer/dist/*.msi 2>/dev/null || true); \
	if [ -n "$$MSI_FILES" ]; then \
		WIN_DIR="$$DOCS_REPO/repo/server/windows/$$VERSION"; \
		mkdir -p "$$WIN_DIR"; \
		for f in $$MSI_FILES; do \
			cp "$$f" "$$WIN_DIR/"; \
			if [ -f "$$f.sha256" ]; then cp "$$f.sha256" "$$WIN_DIR/"; fi; \
			echo "  Staged: $$(basename $$f) -> $$WIN_DIR/"; \
		done; \
		STAGED="$$STAGED windows"; \
	else \
		echo "  No .msi packages found"; \
		MISSING="$$MISSING windows"; \
	fi; \
	echo ""; \
	\
	echo "--- Snap packages ---"; \
	echo "  Skipped: snaps are published directly to the Snap Store via 'make deploy-snap'"; \
	echo "  (snap files exceed GitHub's 100MB file size limit)"; \
	echo ""; \
	\
	echo "--- Staging FreeBSD packages ---"; \
	FBSD_FILES=$$(ls installer/dist/*.pkg installer/dist/*freebsd* 2>/dev/null | grep -i freebsd || true); \
	if [ -n "$$FBSD_FILES" ]; then \
		FBSD_DIR="$$DOCS_REPO/repo/server/freebsd/$$VERSION"; \
		mkdir -p "$$FBSD_DIR"; \
		for f in $$FBSD_FILES; do \
			cp "$$f" "$$FBSD_DIR/"; \
			echo "  Staged: $$(basename $$f) -> $$FBSD_DIR/"; \
		done; \
		STAGED="$$STAGED freebsd"; \
	else \
		echo "  No FreeBSD packages found"; \
		MISSING="$$MISSING freebsd"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging OpenBSD packages ---"; \
	OBSD_FILES=$$(ls installer/dist/*openbsd* 2>/dev/null || true); \
	if [ -n "$$OBSD_FILES" ]; then \
		OBSD_DIR="$$DOCS_REPO/repo/server/openbsd/$$VERSION"; \
		mkdir -p "$$OBSD_DIR"; \
		for f in $$OBSD_FILES; do \
			[ -f "$$f" ] || continue; \
			cp "$$f" "$$OBSD_DIR/"; \
			if [ -f "$$f.sha256" ]; then cp "$$f.sha256" "$$OBSD_DIR/"; fi; \
			echo "  Staged: $$(basename $$f) -> $$OBSD_DIR/"; \
		done; \
		STAGED="$$STAGED openbsd"; \
	else \
		echo "  No OpenBSD packages found"; \
		MISSING="$$MISSING openbsd"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging NetBSD packages ---"; \
	NBSD_FILES=$$(ls installer/dist/*netbsd* 2>/dev/null || true); \
	if [ -n "$$NBSD_FILES" ]; then \
		NBSD_DIR="$$DOCS_REPO/repo/server/netbsd/$$VERSION"; \
		mkdir -p "$$NBSD_DIR"; \
		for f in $$NBSD_FILES; do \
			[ -f "$$f" ] || continue; \
			cp "$$f" "$$NBSD_DIR/"; \
			if [ -f "$$f.sha256" ]; then cp "$$f.sha256" "$$NBSD_DIR/"; fi; \
			echo "  Staged: $$(basename $$f) -> $$NBSD_DIR/"; \
		done; \
		STAGED="$$STAGED netbsd"; \
	else \
		echo "  No NetBSD packages found"; \
		MISSING="$$MISSING netbsd"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging Alpine packages ---"; \
	APK_FILES=$$(ls installer/dist/*alpine*.apk 2>/dev/null || true); \
	if [ -n "$$APK_FILES" ]; then \
		APK_DIR="$$DOCS_REPO/repo/server/alpine/$$VERSION"; \
		mkdir -p "$$APK_DIR"; \
		for f in $$APK_FILES; do \
			cp "$$f" "$$APK_DIR/"; \
			if [ -f "$$f.sha256" ]; then cp "$$f.sha256" "$$APK_DIR/"; fi; \
			echo "  Staged: $$(basename $$f) -> $$APK_DIR/"; \
		done; \
		STAGED="$$STAGED alpine"; \
	else \
		echo "  No Alpine .apk packages found"; \
		MISSING="$$MISSING alpine"; \
	fi; \
	echo ""; \
	\
	echo "--- Staging checksums and SBOMs ---"; \
	SHA_FILES=$$(ls installer/dist/*.sha256 2>/dev/null || true); \
	if [ -n "$$SHA_FILES" ]; then \
		echo "  Checksum files will be copied alongside their packages"; \
	fi; \
	if [ -d sbom ]; then \
		SBOM_DIR="$$DOCS_REPO/repo/server/sbom/$$VERSION"; \
		mkdir -p "$$SBOM_DIR"; \
		cp sbom/*.json "$$SBOM_DIR/" 2>/dev/null || true; \
		echo "  Staged SBOM files -> $$SBOM_DIR/"; \
	fi; \
	echo ""; \
	\
	echo "=========================================="; \
	echo "Staging Summary (v$$VERSION)"; \
	echo "=========================================="; \
	echo ""; \
	if [ -n "$$STAGED" ]; then \
		echo "Staged platforms:$$STAGED"; \
	else \
		echo "No packages were staged."; \
	fi; \
	if [ -n "$$MISSING" ]; then \
		echo "Missing platforms:$$MISSING"; \
		echo ""; \
		echo "Run deploy-docs-repo on other machines to stage those platforms."; \
		echo "Each run is additive - existing packages are preserved."; \
	fi; \
	echo ""; \
	echo "When all platforms are staged and GitHub access is restored:"; \
	echo "  cd $$DOCS_REPO"; \
	echo "  git add repo/"; \
	echo "  git commit -m 'Release sysmanage v$$VERSION'"; \
	echo "  git push"

# Full release pipeline with interactive confirmation
release-local:
	@echo "=================================================="
	@echo "SysManage Server - Local Release Pipeline"
	@echo "=================================================="
	@echo ""
	@set -e; \
	if [ -n "$$VERSION" ]; then \
		echo "Using VERSION from environment: $$VERSION"; \
	else \
		VERSION=$$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//'); \
		if [ -z "$$VERSION" ]; then \
			VERSION="0.1.0"; \
			echo "No git tags found, using default version: $$VERSION"; \
		else \
			echo "Using version from git tag: $$VERSION"; \
		fi; \
	fi; \
	echo "Version: $$VERSION"; \
	echo ""; \
	\
	OS_TYPE=$$(uname -s); \
	echo "Detected OS: $$OS_TYPE"; \
	echo ""; \
	echo "This will run the release pipeline for the current platform."; \
	echo "Each step requires confirmation before proceeding."; \
	echo ""; \
	\
	echo "--- Step 1: Build packages for current platform ---"; \
	case "$$OS_TYPE" in \
		Linux) \
			if [ -f /etc/os-release ] && grep -qE "^ID=\"?(opensuse|sles)" /etc/os-release 2>/dev/null; then \
				BUILD_TARGET="installer-rpm-opensuse"; \
			elif [ -f /etc/redhat-release ]; then \
				BUILD_TARGET="installer-rpm-centos"; \
			else \
				BUILD_TARGET="installer-deb"; \
			fi; \
			;; \
		Darwin) \
			BUILD_TARGET="installer-macos"; \
			;; \
		FreeBSD) \
			BUILD_TARGET="installer-freebsd"; \
			;; \
		NetBSD) \
			BUILD_TARGET="installer-netbsd"; \
			;; \
		OpenBSD) \
			BUILD_TARGET="installer-openbsd"; \
			;; \
		MINGW*|MSYS*) \
			BUILD_TARGET="installer-msi-all"; \
			;; \
		*) \
			echo "WARNING: Unknown OS $$OS_TYPE, defaulting to installer-deb"; \
			BUILD_TARGET="installer-deb"; \
			;; \
	esac; \
	printf "Build packages with 'make $$BUILD_TARGET'? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) \
			export VERSION; \
			$(MAKE) $$BUILD_TARGET; \
			;; \
		*) echo "Skipped."; ;; \
	esac; \
	echo ""; \
	\
	echo "--- Step 2: Generate SBOM ---"; \
	printf "Generate SBOM with 'make sbom'? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) $(MAKE) sbom; ;; \
		*) echo "Skipped."; ;; \
	esac; \
	echo ""; \
	\
	echo "--- Step 3: Generate checksums ---"; \
	printf "Generate checksums with 'make checksums'? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) $(MAKE) checksums; ;; \
		*) echo "Skipped."; ;; \
	esac; \
	echo ""; \
	\
	echo "--- Step 4: Generate release notes ---"; \
	printf "Generate release notes with 'make release-notes'? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) export VERSION; $(MAKE) release-notes; ;; \
		*) echo "Skipped."; ;; \
	esac; \
	echo ""; \
	\
	echo "--- Step 5: Stage to docs repo ---"; \
	printf "Stage packages to sysmanage-docs with 'make deploy-docs-repo'? [y/N] "; \
	read REPLY; \
	case "$$REPLY" in \
		[Yy]*) export VERSION; $(MAKE) deploy-docs-repo; ;; \
		*) echo "Skipped."; ;; \
	esac; \
	echo ""; \
	\
	if [ "$$OS_TYPE" = "Linux" ]; then \
		echo "--- Step 6: Deploy to Launchpad ---"; \
		printf "Upload to Launchpad PPA with 'make deploy-launchpad'? [y/N] "; \
		read REPLY; \
		case "$$REPLY" in \
			[Yy]*) export VERSION; $(MAKE) deploy-launchpad; ;; \
			*) echo "Skipped."; ;; \
		esac; \
		echo ""; \
		\
		echo "--- Step 7: Deploy to OBS ---"; \
		printf "Upload to OBS with 'make deploy-obs'? [y/N] "; \
		read REPLY; \
		case "$$REPLY" in \
			[Yy]*) export VERSION; $(MAKE) deploy-obs; ;; \
			*) echo "Skipped."; ;; \
		esac; \
		echo ""; \
		\
		echo "--- Step 8: Deploy to COPR ---"; \
		printf "Upload to COPR with 'make deploy-copr'? [y/N] "; \
		read REPLY; \
		case "$$REPLY" in \
			[Yy]*) export VERSION; $(MAKE) deploy-copr; ;; \
			*) echo "Skipped."; ;; \
		esac; \
		echo ""; \
		\
		echo "--- Step 9: Deploy to Snap Store ---"; \
		printf "Publish snap with 'make deploy-snap'? [y/N] "; \
		read REPLY; \
		case "$$REPLY" in \
			[Yy]*) export VERSION; $(MAKE) deploy-snap; ;; \
			*) echo "Skipped."; ;; \
		esac; \
		echo ""; \
		\
		echo "--- Step 10: Build Alpine packages (requires Docker) ---"; \
		if command -v docker >/dev/null 2>&1; then \
			printf "Build Alpine .apk packages with 'make installer-alpine'? [y/N] "; \
			read REPLY; \
			case "$$REPLY" in \
				[Yy]*) export VERSION; $(MAKE) installer-alpine; ;; \
				*) echo "Skipped."; ;; \
			esac; \
		else \
			echo "  Docker not found, skipping Alpine packages."; \
		fi; \
		echo ""; \
	else \
		echo "(Steps 6-10 skipped: Linux-only deploy targets)"; \
		echo ""; \
	fi; \
	\
	echo "=========================================="; \
	echo "Release pipeline complete for v$$VERSION"; \
	echo "=========================================="; \
	echo ""; \
	echo "Summary:"; \
	echo "  Platform: $$OS_TYPE"; \
	echo "  Version:  $$VERSION"; \
	echo ""; \
	echo "Next steps:"; \
	echo "  - Run 'make release-local' on other machines for additional platforms"; \
	echo "  - When all platforms are done, commit and push sysmanage-docs"

# One command to FIX a failing i18n gate, in the order that actually works.
# The check side is already composed by `make lint`; this is the other half,
# and the ordering used to live only in someone's head.  --requeue is the step
# that was missing from every written instruction: `make translate` only acts
# on "[TODO] " values, so a STALE or English-identical value has to be re-marked
# BEFORE translating or the run has nothing to do and the gate stays red.
# Source hashes are recorded by the translate run itself, so there is no
# separate baseline step (see scripts/i18n_hashes.py).
# THE one command to run when an i18n gate fails.  Mirrors sysmanage-agent's
# target of the same name.  i18n-compile-backend is NOT optional: translate
# rewrites backend .po, and without a recompile the runtime keeps serving the
# previous .mo, so the gate goes green while the app still shows the old text.
i18n-fix: $(VENV_ACTIVATE)
	@echo "=== i18n fix: seed -> requeue -> translate -> compile -> validate -> verify ==="
	@$(MAKE) --no-print-directory i18n-seed
	@$(PYTHON) scripts/i18n_strict.py --requeue
	@$(MAKE) --no-print-directory translate SERVICE=$(SERVICE)
	@$(MAKE) --no-print-directory i18n-compile-backend
	@$(MAKE) --no-print-directory i18n-validate
	@$(MAKE) --no-print-directory i18n-strict
	@echo "[OK] i18n gate green"

# Burn down the markup baseline: requeue the broken values, refill them from
# the translation service, drop what is now clean, then re-verify.  NOT part of
# `make lint` on purpose -- it needs the GPU service (so it cannot run in CI),
# it REWRITES translations, and model output varies run to run.  Detection is
# automatic; fixing is a deliberate act.
i18n-markup-fix: $(VENV_ACTIVATE)
	@echo "=== i18n markup fix: requeue -> translate -> prune -> verify ==="
	@$(PYTHON) scripts/i18n_check_markup.py --requeue
	@$(MAKE) --no-print-directory translate SERVICE=$(SERVICE)
	@$(PYTHON) scripts/i18n_check_markup.py --prune
	@$(MAKE) --no-print-directory i18n-markup
	@echo "[OK] i18n markup gate green"

# The four repos each carry a copy of the shared i18n gate; only the SURFACES
# block and the license header may differ.  Skips siblings that are not checked
# out, so it is safe in single-repo CI.
i18n-sync-check:
	@$(PYTHON) scripts/sync_i18n_tooling.py --check

i18n-sync:
	@$(PYTHON) scripts/sync_i18n_tooling.py

# Gate: every Pro+ engine code this repo dispatches to must exist in ModuleCode
# AND appear in a tier.  An unregistered engine can never be licensed, so the
# shim answers "requires a Professional+ license" forever with nothing logged.
# Also cross-checks FEATURE codes against the Pro+ license generator when that
# repo is checked out beside this one: a feature the generator issues but this
# repo cannot name makes FeatureCode(value) raise on a valid license.
check-engine-codes:
	@$(PYTHON) scripts/check_engine_codes.py

.PHONY: check-engine-codes

# ---------------------------------------------------------------------------
# Supply-chain and backdoor defenses (ROADMAP 28.28).  The targets live in
# supply-chain.mk, which is identical in all four repositories; these are the
# per-repository settings it reads.
# ---------------------------------------------------------------------------
SUPPLY_PY := $(PYTHON)
SUPPLY_SEMGREP := $(SEMGREP)
ifeq ($(OS),Windows_NT)
SUPPLY_SEMGREP_DEP :=
else
SUPPLY_SEMGREP_DEP := $(SEMGREP)
endif
SUPPLY_DEPTRY_ARGS := backend --known-first-party backend --config deptry.toml \
	--requirements-files requirements-prod.txt --extend-exclude "backend/tests|backend/benchmarks"
# vulture's false positives, by name (each is used, just not where vulture
# looks): dependencies = the FastAPI JWTBearer() auth dependency, kept for
# its side effect; container_id = path parameters of the unlicensed container
# stubs (proplus_routes_stubs.py), named by the route; parent_names = the
# Alembic include_name callback's signature; repository_mirroring_* =
# imports that register their routes (repository_mirroring.py).
SUPPLY_VULTURE_ARGS := backend --min-confidence 80 \
	--exclude backend/tests,backend/security/pqnative/vendor \
	--ignore-names "dependencies,container_id,parent_names,repository_mirroring_*"
SUPPLY_MYPY_ARGS := backend --python-executable $(PYTHON) --python-version 3.11 --ignore-missing-imports
# At zero, so a new finding fails: vulture (2026-12-23), osv and deptry
# (2026-12-25; deptry's reviewed exceptions are in deptry.toml).
SUPPLY_GATING := vulture osv deptry
# What this repository ships, locked: lint-osv-shipped (gating) scans these.
SUPPLY_OSV_LOCKFILES := requirements-lock.txt frontend/package-lock.json \
	installer/alpine/requirements-lock-alpine.txt \
	installer/alpine/requirements-lock-alpine-old-rust.txt \
	canary/requirements-lock-canary.txt
include supply-chain.mk

# Hash-pinned runtime dependencies (ROADMAP 28.28, 2026-12-20).
# requirements-prod.txt (the minimum-version source list, from requirements.txt)
# is locked into requirements-lock.txt: one version per dependency for every
# platform the releases build for, each file's SHA-256 and SHA-512.  Run
# lock-requirements after changing requirements.txt and review the diff;
# lint-requirements-lock (in `make lint` and the release's gate) fails when
# the lock no longer matches the source list.  The tool venv and the
# downloaded files live in ~/.cache/sysmanage-lock, never /tmp.
# LOCK_ARGS=--keep: a dependency added or removed, every other project
# left at its locked version.
lock-requirements:
	@$(PYTHON3) scripts/update-requirements-prod.py >/dev/null
	@$(PYTHON3) scripts/requirements_lock.py lock $(LOCK_ARGS)

lint-requirements-lock:
	@$(PYTHON3) scripts/update-requirements-prod.py >/dev/null
	@$(PYTHON3) scripts/requirements_lock.py check

.PHONY: lock-requirements lint-requirements-lock

# The shared supply-chain scripts, rules and supply-chain.mk must match their
# master copies here in every sibling repo (skips siblings not checked out).
supply-chain-sync-check:
	@$(PYTHON) scripts/sync_supply_chain_tooling.py --check
	@$(PYTHON) scripts/ci_security_matrix.py --check

supply-chain-sync:
	@$(PYTHON) scripts/sync_supply_chain_tooling.py

.PHONY: supply-chain-sync-check supply-chain-sync

# The BSD cross-build tooling (installer/cross, installer/bsd-python, the
# lab's runtime-leg.sh) must match its master copies here in
# sysmanage-agent (skipped when that repo is not checked out beside this one).
sync-cross-tooling-check:
	@$(PYTHON) scripts/sync_cross_tooling.py --check

sync-cross-tooling:
	@$(PYTHON) scripts/sync_cross_tooling.py

.PHONY: sync-cross-tooling-check sync-cross-tooling

# Everything the packages bundle has a reason, a pin and a release that still
# needs it (bundled-components.yaml).  This repository's pins only; the weekly
# os-freshness workflow also passes --agent-repo and --docs-repo.
lint-bundled-components:
	@$(PYTHON) scripts/check_bundled_components.py

.PHONY: lint-bundled-components

# Every way to make an agent act (ROADMAP 28.1): what the agent accepts, who
# sends each command (route or background job) and the roles checked there,
# joined with the hand-kept security/command-inventory.yaml into
# docs/security/command-inventory.md.  NOT part of `make lint`: it reads the
# sibling sysmanage-agent checkout (and sysmanage-professional-plus when it is
# there), which may be absent; without the agent it says so and passes.  The
# weekly os-freshness workflow runs it with --agent-repo.
COMMAND_INVENTORY_PROPLUS ?= ../sysmanage-professional-plus
COMMAND_INVENTORY_ARGS ?= $(if $(wildcard $(COMMAND_INVENTORY_PROPLUS)/module-source),--proplus-repo $(COMMAND_INVENTORY_PROPLUS),)

command-inventory: $(VENV_ACTIVATE)
	@$(PYTHON) scripts/command_inventory.py $(COMMAND_INVENTORY_ARGS)

lint-command-inventory: $(VENV_ACTIVATE)
	@echo "=== Command inventory (security/command-inventory.yaml) ==="
	@$(PYTHON) scripts/command_inventory.py --check $(COMMAND_INVENTORY_ARGS)

lint-login-only-routes: $(VENV_ACTIVATE)
	@echo "=== Command-sending routes without a role check (security/login-only-routes.yaml) ==="
	@$(PYTHON) scripts/check_login_only_routes.py $(if $(wildcard ../sysmanage-professional-plus/module-source),--proplus-repo ../sysmanage-professional-plus)

.PHONY: command-inventory lint-command-inventory lint-login-only-routes

# Cognitive complexity at 15 (SonarQube's python:S3776 threshold) for every
# Python function outside tests, Cython engines included: refactor, never
# suppress (ROADMAP 28.34).  scripts/check_cognitive_complexity.py is shared
# from sysmanage (sync_supply_chain_tooling.py).
lint-complexity:
	@$(PYTHON) scripts/check_cognitive_complexity.py backend scripts installer

# This codebase's own semgrep rules (ROADMAP 28.7): a command field reaching a
# program or path unvalidated, root around elevate(), a route without
# authentication.  Gating in `lint` and in CI (supply-chain.yml).  A finding
# is fixed, or suppressed on its line with the reason:
# # nosemgrep: <rule-id> -- <why>.
lint-codebase-rules: $(SEMGREP)
	@$(PYTHON) scripts/run_codebase_rules.py --semgrep $(SEMGREP)
