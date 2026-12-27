<div align="center">
  <img src="sysmanage-logo.svg" alt="SysManage" width="330"/>
</div>

# SysManage Server

[![CI/CD Pipeline](https://github.com/bceverly/sysmanage/actions/workflows/ci.yml/badge.svg)](https://github.com/bceverly/sysmanage/actions/workflows/ci.yml)
[![Python Version](https://img.shields.io/badge/python-3.10--3.14-blue.svg)](https://python.org)
[![Node.js Version](https://img.shields.io/badge/node.js-20.x-green.svg)](https://nodejs.org)
[![License](https://img.shields.io/badge/license-AGPLv3-blue.svg)](LICENSE)
[![Code style: black](https://img.shields.io/badge/code%20style-black-000000.svg)](https://github.com/psf/black)
[![Linting](https://img.shields.io/badge/pylint-10.00/10-brightgreen.svg)](https://github.com/PyCQA/pylint)
[![TypeScript](https://img.shields.io/badge/eslint-0%20warnings-brightgreen.svg)]()
[![Security: bandit](https://img.shields.io/badge/bandit-passing-brightgreen.svg)](https://github.com/PyCQA/bandit) [![Security: semgrep](https://img.shields.io/badge/semgrep-scan-brightgreen.svg)](https://semgrep.dev/) [![Security: safety](https://img.shields.io/badge/safety-passing-brightgreen.svg)](https://pypi.org/project/safety/) [![Security: snyk](https://img.shields.io/badge/snyk-monitored-brightgreen.svg)](https://snyk.io/) [![Security: trufflehog](https://img.shields.io/badge/trufflehog-clean-brightgreen.svg)](https://github.com/trufflesecurity/trufflehog)
[![Backend Test Coverage](https://img.shields.io/badge/backend%20test%20coverage-90%25-brightgreen.svg)]()
[![UI Tests](https://img.shields.io/badge/ui%20tests-passing-brightgreen.svg)]()
[![Performance Tests](https://img.shields.io/badge/performance%20tests-optimized-brightgreen.svg)]()
[![Load Tests](https://github.com/bceverly/sysmanage/actions/workflows/load-tests.yml/badge.svg)](https://github.com/bceverly/sysmanage/actions/workflows/load-tests.yml)
[![Bugs](https://sonarcloud.io/api/project_badges/measure?project=bceverly_sysmanage&metric=bugs)](https://sonarcloud.io/summary/new_code?id=bceverly_sysmanage) [![Vulnerabilities](https://sonarcloud.io/api/project_badges/measure?project=bceverly_sysmanage&metric=vulnerabilities)](https://sonarcloud.io/summary/new_code?id=bceverly_sysmanage) [![Code Smells](https://sonarcloud.io/api/project_badges/measure?project=bceverly_sysmanage&metric=code_smells)](https://sonarcloud.io/summary/new_code?id=bceverly_sysmanage)

A modern, cross-platform system monitoring and management platform with real-time WebSocket communication, built with FastAPI and React.

## 📚 Documentation

**Complete documentation is available at [sysmanage.org](https://sysmanage.org)**

### Quick Links
- **🚀 [Getting Started](https://sysmanage.org/docs/getting-started/)** - Quick start guide and tutorials
- **🛠️ [Installation Guide](https://sysmanage.org/docs/server/installation.html)** - Complete server installation
- **⚙️ [Configuration](https://sysmanage.org/docs/server/configuration.html)** - Server configuration options
- **📋 [Reports & PDF Generation](https://sysmanage.org/docs/server/reports.html)** - Comprehensive reporting system
- **🧪 [Testing & Playwright](https://sysmanage.org/docs/server/testing.html)** - Testing strategy and E2E testing
- **🔐 [Security](https://sysmanage.org/docs/security/)** - Security features and best practices
- **🔌 [API Reference](https://sysmanage.org/docs/api/)** - REST API and WebSocket documentation

## Overview

SysManage is a comprehensive system management solution that allows you to monitor and manage remote servers across multiple operating systems (Linux, Windows, macOS, FreeBSD, and OpenBSD). The system consists of:

- **Backend API**: FastAPI-based REST API with WebSocket support
- **Frontend Web UI**: Modern React application built with Vite
- **Database**: PostgreSQL with Alembic migrations and UUID-based primary keys for enhanced security
- **Real-time Communication**: WebSocket-based agent communication

### Key Features

- 🔄 Real-time agent status monitoring via WebSockets
- 📊 System metrics and health monitoring
- 📋 **Comprehensive Reporting System with PDF Generation**
- 🔐 JWT-based authentication with mTLS security
- 👥 Multi-user management system with RBAC
- 🏢 Fleet-based host organization
- 🖥️ Cross-platform agent support with auto-discovery
- 📱 Responsive web interface
- 🌍 Multi-language support (14 languages including RTL support)
- 🛡️ Enterprise-grade security scanning and monitoring
- ⚡ Ubuntu Pro Master Key management for bulk enrollment
- 🛰️ Air-gapped (offline) operation: key/device management, optical/USB media transfer, offline CVE & repository sync
- 🌐 Multi-site federation: coordinator/site Server Roles with rollup reporting and command dispatch
- 📦 Content lifecycle management: Satellite-style content views + lifecycle environments (Library → Dev → Test → Prod) with gated promotion, rollback, composites, air-gap export, and federated site sync
- 🅢 Snap store proxy: capture Snapcraft packages by channel (offline assertions + blobs), promote them through content-view environments, and serve/install them on repointed agents -- including air-gapped
- ⚙️ Desired-state configuration management: profiles applied pull-style over the existing agent channel (Ansible, PowerShell DSC v3, Puppet, Salt, Chef), scheduled enforcement per host/tag/site, and run history with idempotency reporting
- 🚀 Fleet-scale configuration jobs: reusable inventories built from hosts, tags and sites, job templates with per-template concurrency and cron scheduling, and bounded-wave dispatch that records a per-host outcome for every machine it touched
- 🔎 Configuration drift analysis: per-profile baselines, golden-host comparison against live inventory, a drift dashboard with `config_drift` alert rules, one-click remediate-to-baseline, and remediation playbooks that repair a single divergence (optionally unattended) instead of re-applying a whole baseline
- 🛡️ PostgreSQL high availability: runs against a Patroni / pg_auto_failover / Stolon cluster and survives a primary failover unattended -- proxy VIP or libpq multi-host DSN, with pre-ping reconnect and bounded retry through the promotion window

## Installation

Run the server from a signed native package. The packages bring Python, the
built web interface, nginx and OpenBAO, generate this installation's secrets,
and install the service, so there is nothing to build. SysManage does not
publish container images.

**📖 Per-platform instructions (Debian, the RHEL family, openSUSE, Arch Linux,
Alpine, Snap, macOS, Windows and the BSDs):
[sysmanage.org/docs/server/installation.html](https://sysmanage.org/docs/server/installation.html)**

### Quick Start (Ubuntu 22.04, 24.04 or 26.04 LTS)

```bash
# 1. Install the server from the signed Launchpad PPA, with a local PostgreSQL
sudo add-apt-repository ppa:bceverly/sysmanage
sudo apt update
sudo apt install sysmanage postgresql

# 2. Create the database
sudo -u postgres createuser sysmanage
sudo -u postgres createdb sysmanage -O sysmanage
sudo -u postgres psql -c "ALTER USER sysmanage WITH PASSWORD 'choose-a-strong-password';"

# 3. Set the database password and admin_userid (your email address)
sudo vim /etc/sysmanage.yaml

# 4. Create the database schema
sudo sysmanage-migrate

# 5. Install a TLS certificate at /etc/sysmanage/tls/server.crt and server.key
#    (or point nginx at yours), then start
sudo systemctl start sysmanage
sudo systemctl restart nginx
```

Open `https://your-server.example.com/` and sign in as `admin_userid` with the
recovery password the package generated (`sudo grep admin_password
/etc/sysmanage.yaml`). Inbound 443 (and 80 for the redirect) is the only port
the server needs.

Other channels, all signed: the SysManage APT repository for Debian
(`https://repo.sysmanage.org/server/deb`, key fingerprint
`896E ED43 9F5E 9BB1 FCA6 69A5 E033 E691 377F 0AE3`), Fedora Copr
`bceverly/sysmanage` for the RHEL family 9 and 10, the openSUSE Build Service,
the Snap Store (`sudo snap install sysmanage`), winget
(`winget install sysmanage.sysmanage`), Homebrew
(`brew install --cask bceverly/tap/sysmanage`) and the AUR. The Alpine, BSD,
macOS `.pkg` and Windows `.msi` downloads are not signed; check the `.sha256`
published next to each one before installing.

## Building from Source (Development)

For working on SysManage itself. A source checkout runs the development
server (Vite on port 3000, API on 8080); do not use it in production.

**Prerequisites:**

- **Python**: 3.10-3.14 (tested across the full range in CI)
- **Node.js**: 20.x or higher (22.13+ recommended for Artillery performance testing)
- **PostgreSQL**: 12 or newer
- **OS**: Linux, macOS, Windows, FreeBSD, OpenBSD or NetBSD

```bash
# 1. Clone and install the development tools and dependencies
git clone https://github.com/bceverly/sysmanage.git
cd sysmanage
make install-dev
# Note: Rust is required for some Python dependencies
# FreeBSD users also need: sudo pkg install py311-sqlite3 jpeg-turbo tiff freetype2 png webp lcms2

# 2. Create a PostgreSQL database and user, then the development config
cp sysmanage-dev.yaml.example sysmanage-dev.yaml   # set dev_mode: true and the database

# 3. Initialize the checkout: new secrets, admin user, OpenBAO.
#    This DROPS every table in the configured database.
scripts/sysmanage_secure_installation

# 4. Start the application
make start
```

The secure-installation script is only for source checkouts; package installs
do their own setup and must not run it.

## Development

### Running Tests
```bash
# Run all tests
make test

# Backend tests only
python -m pytest tests/ -v

# Frontend tests only
cd frontend && npm test

# End-to-End tests (optional - requires Playwright)
# Note: Playwright may not be available on all platforms (e.g., OpenBSD)
npm run test:e2e

# Linting
make lint
```

### Code Quality Standards
- **Backend**: Perfect 10.00/10 PyLint score, Black formatting, Bandit security scanning
- **Frontend**: 0 ESLint warnings, TypeScript strict mode
- **Security**: Comprehensive automated security scanning (Bandit, Semgrep, Safety, Snyk, TruffleHog)
- **Testing**: Comprehensive pytest backend suite, Vitest frontend tests, and optional Playwright E2E. Coverage is enforced by a CI ratchet that only moves up -- backend holds a ≥70% floor; the frontends climb toward backend parity per the ROADMAP coverage ladder

## Project Structure

```
sysmanage/
├── backend/                 # FastAPI backend
│   ├── api/                # REST API endpoints
│   ├── auth/               # JWT authentication
│   ├── persistence/        # Database models and ORM
│   └── websocket/          # WebSocket communication
├── frontend/               # React frontend (Vite-based)
│   ├── src/Components/     # React components
│   └── src/Pages/          # Page components
├── tests/                  # Backend Python tests
├── alembic/                # Database migrations
└── requirements.txt        # Python dependencies
```

## API Documentation

When running the backend server, interactive API documentation is available at:
- **Swagger UI**: http://localhost:6443/docs
- **ReDoc**: http://localhost:6443/redoc

## Internationalization

SysManage supports 14 languages with full localization:

| Language | Code | Status |
|----------|------|--------|
| English | `en` | ✅ Complete |
| Spanish | `es` | ✅ Complete |
| French | `fr` | ✅ Complete |
| German | `de` | ✅ Complete |
| Italian | `it` | ✅ Complete |
| Portuguese | `pt` | ✅ Complete |
| Dutch | `nl` | ✅ Complete |
| Japanese | `ja` | ✅ Complete |
| Simplified Chinese | `zh_CN` | ✅ Complete |
| Traditional Chinese | `zh_TW` | ✅ Complete |
| Korean | `ko` | ✅ Complete |
| Russian | `ru` | ✅ Complete |
| Arabic | `ar` | ✅ Complete (RTL) |
| Hindi | `hi` | ✅ Complete |

## Security

SysManage implements enterprise-grade security features:

### 🔐 Secure Installation
- **Secure Installation Script**: `scripts/sysmanage_secure_installation` must be run on new installations
- **Unique Security Tokens**: Generates unique JWT secrets and salt values for each installation
- **Initial Admin User**: Creates the first administrative user with secure credentials
- **Configuration Hardening**: Applies security best practices to configuration files

### 🛡️ Database Security
- **UUID-Based Primary Keys**: All database tables use UUIDs instead of sequential integers
- **Prevents Information Leakage**: UUIDs eliminate predictable ID enumeration attacks
- **Replay Attack Protection**: Non-sequential identifiers prevent replay attacks
- **Enhanced Privacy**: Resource URLs cannot be easily guessed or scraped
- **GDPR Compliance**: Supports data anonymization through non-correlatable identifiers

### 🔒 Core Security Features
- **Authentication**: JWT-based with token rotation and refresh
- **Authorization**: Role-based access control (RBAC)
- **Communication**: Mutual TLS (mTLS) for agent connections
- **Encryption**: End-to-end encrypted communication
- **Scanning**: Automated security vulnerability scanning
- **Policies**: Configurable password policies and account security

### MITRE "Lucky 13" (Unforgivable Vulnerabilities)

We test explicitly for the thirteen weakness classes in Steve Christey's
[*Unforgivable Vulnerabilities*](https://cwe.mitre.org/documents/unforgivable_vulns/unforgivable.pdf)
(MITRE, Black Hat USA 2007) -- flaws so well known and so cheap to find that
shipping one is unforgivable. The checks live in `tests/lucky13/`, every test
names its number and CWE, and CI runs them as their own named step on every
push. The agent, Professional+ and documentation repositories run their own
`tests/lucky13` (or equivalent) the same way.

| # | Class (CWE) | How the server is checked |
|---|---|---|
| 1 | Buffer overflow (120) | 100 KB fields on every sign-in and enrollment form; 8 KB path values on every route: refused cleanly, never a 5xx |
| 2 | Cross-site scripting (79) | No raw HTML sinks in the frontend; every server-built HTML response reviewed |
| 3 | Directory traversal (23) | `../..` and absolute paths in every path parameter |
| 4 | Remote file inclusion (98) | No `eval`/`exec`/dynamic import of request data; engines load only after signature verification |
| 5 | SQL injection (89) | `' OR 1=1` in the login and every id parameter: no login, no crash |
| 6 | World-writable files (276) | Code, scripts and installers never create world-writable files |
| 7 | Direct request (425) | Every route needs a login or is on a reviewed public list with its reason; every protected route refuses an anonymous call |
| 8 | Auth bypass via `authenticated=1` (472) | Forged cookies, headers, query and form fields on every protected route |
| 9 | Home-grown crypto (327) | No weak or hand-rolled cryptography; security code uses `secrets`, not `random` |
| 10 | Privilege escalation via Help (271) | The privileged server never launches a browser, help viewer or shell UI |
| 11 | Symlink following (61) | No predictable temporary paths |
| 12 | Hard-coded / default password (259) | Example configurations may hold only placeholders; installers generate each install's JWT secret, salt and recovery password; a placeholder or well-known password never signs in |
| 13 | Integer overflow (190) | `0xffffffff`, 2^63 and negative values in every integer path and query parameter |

Run them locally with `make test-lucky13` (also part of `make security` and
`make test`).

**📖 For complete security documentation, visit [sysmanage.org/docs/security/](https://sysmanage.org/docs/security/)**

## Deployment

### Development
```bash
make start    # backend + frontend dev server + OpenBAO
make stop
```

### Production
Install a package (`.deb`, `.rpm`, BSD package or port, macOS `.pkg`,
Windows `.msi`) rather than running the server by hand; every installer
sets it up the same way:

- **nginx is the only listener on the network.**  It terminates TLS on
  443 (80 only redirects), serves the built web UI from
  `frontend/dist/`, and proxies `/api/` and the agent WebSocket to the
  backend.  That is the whole firewall requirement: inbound 443 on the
  server, outbound 443 from each agent.
- **The backend listens on loopback only** (`api.host: localhost`,
  `api.port: 8080` in `/etc/sysmanage.yaml`).  It starts as a service
  (systemd, rc.d, launchd or a Windows service) running
  `python -m backend.main` from the install's virtual environment, never
  a bare `uvicorn` on a public address.
- **Worker processes size themselves** (`api.workers: auto`): CPUs minus
  a quarter, at most one per GB of memory beyond 2 GB, at most 16.  More
  than one worker requires PostgreSQL (the workers elect one leader for
  background work and claim queued messages per host); SQLite always
  runs one.

```bash
# What the service runs (Linux path shown):
/opt/sysmanage/.venv/bin/python -m backend.main
```

**📖 For detailed deployment instructions, visit [sysmanage.org/docs/server/deployment.html](https://sysmanage.org/docs/server/deployment.html)**

## 🧪 Testing

This project uses a **dual conftest architecture** for optimal test performance and database isolation:

- **`/tests/conftest.py`**: Integration tests with full schema (Alembic migrations)
- **`/tests/api/conftest.py`**: Fast API tests with minimal dependencies (manual models)

### Running Tests

```bash
# Run all tests (backend + frontend + UI + performance)
make test

# Run specific test suites
make test-python           # Backend tests only
make test-typescript       # Frontend tests only
make test-playwright        # UI tests only
make test-performance       # Performance tests (Artillery + Playwright + regression analysis)

# Individual test files
python -m pytest tests/api/test_packages.py -v
python -m pytest tests/api/ -q --tb=no
```

#### 🚀 Performance Testing

SysManage includes comprehensive performance testing with multi-OS support:

- **Artillery Load Testing** - API response times, throughput, error rates
- **Playwright Performance** - UI metrics, Core Web Vitals, cross-browser testing
- **Regression Detection** - Statistical analysis with tolerance bands (±15%)
- **Multi-Platform** - Linux, macOS, Windows (FreeBSD supported, OpenBSD partial)

```bash
# Run performance tests locally
make test-performance

# Performance requirements
npm install -g artillery@latest  # For load testing
playwright install               # For browser automation
```

**📊 For detailed performance testing documentation, see [PERFORMANCE_TESTING.md](PERFORMANCE_TESTING.md)**

### ⚠️ Adding New Database Models

**CRITICAL**: When adding new models, update BOTH conftest files:

1. **Main conftest** (automatic): `alembic revision --autogenerate -m "Add NewModel"`
2. **API conftest** (manual): Add SQLite-compatible model definition if API tests need it

**SQLite Compatibility Rules**:
- ✅ Use `Integer` primary keys (not `BigInteger`) for auto-increment
- ✅ Use `String` instead of `Text` for better performance
- ✅ Omit timezone info in `DateTime` columns

See `TESTING.md` for detailed guidelines.

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make changes with tests
4. Ensure all tests pass and linting is clean (`make test lint`)
5. Submit a pull request

**📖 For detailed contribution guidelines, visit [sysmanage.org/docs/](https://sysmanage.org/docs/)**

## Related Projects

- **[SysManage Agent](https://github.com/bceverly/sysmanage-agent)** - Cross-platform agent for system monitoring
- **[Documentation Site](https://github.com/bceverly/sysmanage-docs)** - Source for sysmanage.org documentation

## License

This project is licensed under the GNU Affero General Public License v3.0. See [LICENSE](LICENSE) for details.

## Support

- **📖 Documentation**: [sysmanage.org](https://sysmanage.org)
- **🐛 Issues**: [GitHub Issues](https://github.com/bceverly/sysmanage/issues)
- **💬 Discussions**: [GitHub Discussions](https://github.com/bceverly/sysmanage/discussions)