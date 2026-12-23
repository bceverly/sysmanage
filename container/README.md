# SysManage server container images (maintainers)

The server as two container images and a Docker Compose stack (ROADMAP
28.26).  Operators read the docs page (sysmanage-docs,
`docs/server/docker-compose.html`); this file is for whoever builds,
publishes and changes the images.

## What is here

| File | What it is |
|---|---|
| `Dockerfile` | Both images, from the repository root: `--target server` and `--target nginx` |
| `Dockerfile.dockerignore` | The build context (BuildKit reads it beside the Dockerfile): only what the images need |
| `compose.yaml` | The stack an operator runs: server, PostgreSQL, OpenBAO, nginx, and two helpers |
| `.env.example` | The operator's settings (no secrets); `setup.sh` copies it to `.env` |
| `setup.sh` | First run on the operator's machine: `.env`, the two secret files, the TLS certificate |
| `server/entrypoint.sh` | Server image: wait, migrate (`sysmanage-migrate`), start `backend.main` |
| `server/config_init.py` | Writes `/etc/sysmanage/sysmanage.yaml` once, using `backend.config.install_secrets` |
| `server/openbao-unseal.sh` | Initializes and keeps unsealing OpenBAO with `scripts/openbao_init_unseal.py` |
| `server/wait_for.py` | Readiness checks: PostgreSQL, OpenBAO, `/api/health` |
| `nginx/entrypoint.sh` | nginx image: certificate commands, agent mutual TLS, `nginx -V` record, nginx |
| `nginx/nginx.conf` | The packages' `nginx.conf.in`, minus `user`, logging to the container output |
| `nginx/tls-listen.conf`, `nginx/tls-certificate.conf` | The two includes the packages write at install time |
| `nginx/pq_snippet.py` | Renders the post-quantum include from `scripts/render_nginx_configs.py` at build time |

Nothing is duplicated from the packages: the nginx site is
`installer/ubuntu/sysmanage-nginx.conf` copied in as it is, nginx is built by
`installer/nginx-pq/build-nginx.sh` (OpenSSL from `installer/bsd-python/pins`),
the post-quantum include comes from `PQ_SNIPPET`, the migrations run through
`scripts/sysmanage-migrate`, OpenBAO through `scripts/openbao_init_unseal.py`,
and the install-time secrets through `backend/config/install_secrets.py`.  A
change to any of those reaches the images at the next build.

## How the stack is put together

- **Only nginx publishes ports** (80 and 443, or `SYSMANAGE_HTTP_PORT` /
  `SYSMANAGE_HTTPS_PORT`).  The server runs with `network_mode:
  service:nginx`, so it binds `127.0.0.1:8080` in nginx's network namespace,
  exactly as on a package installation, and the site's `proxy_pass
  http://127.0.0.1:8080` is unchanged.  No `api.allow_public_bind`.
- **PostgreSQL and OpenBAO** are on an `internal: true` network: no published
  port, no route out.  nginx (and so the server) is on both networks; the
  server reaches the internet (license server, engines, feeds) through the
  `frontend` network.
- **Accounts**: the server runs as uid 10001 (`sysmanage`), nginx as uid
  10101 (`sysmanage-nginx`), both with every capability dropped and
  `no-new-privileges`.  nginx binds 80/443 through the namespaced sysctl
  `net.ipv4.ip_unprivileged_port_start=0`, not a file capability (which
  `no-new-privileges` would ignore).  The two helpers run as root with only
  `CHOWN` (and `DAC_READ_SEARCH` for config-init, to read the secret files),
  so the files they write are root's and the server can read but not change
  them -- the packages' ownership rule (2026-12-08).
- **Volumes**, and who mounts them:

  | Volume | Path | Mounted by |
  |---|---|---|
  | `db` | `/var/lib/postgresql` | postgres |
  | `openbao-data` | `/openbao/file` | openbao |
  | `openbao-keys` | `/var/lib/openbao-keys` (unseal key, root token) | openbao-unseal only |
  | `config` | `/etc/sysmanage` (yaml, OpenBAO token) | config-init, openbao-unseal, sysmanage |
  | `certs` | `/etc/sysmanage/certs` (agent CA, ML-DSA identity) | sysmanage; nginx read-only |
  | `data` | `/var/lib/sysmanage` (license, post-quantum flags, air-gap trees) | sysmanage; nginx read-only |
  | `engines` | `/var/lib/sysmanage/modules` (Professional+ engines) | sysmanage |
  | `tls` | `/etc/sysmanage/tls` (nginx's certificate) | nginx |
  | `nginx-run` | `/run/sysmanage-nginx` (`nginx -V`, nginx's proxy secret) | nginx; sysmanage read-only, through nginx's group |

  A named volume starts as a copy of the directory it is first mounted on,
  owner included, in whichever container mounts it first.  So every
  directory both images mount has the same numeric owner in both images.
  Change one, change the other.

## First run and secrets

1. `setup.sh` writes `secrets/db_password` and `secrets/admin_password` (32
   random letters and digits, mode 0600, never printed) and copies `.env`.
   With `--self-signed NAME` or `--cert/--key` it installs the certificate
   into the `tls` volume through the nginx image (`install-cert` reads the
   PEM from standard input, because the host files are readable by their
   owner only).
2. `config-init` (root, no network) writes `sysmanage.yaml` once:
   database and OpenBAO locations from the environment, the database
   password and recovery password from the compose secrets (files, not
   environment variables, which `docker inspect` shows), then
   `install_secrets.apply_to_file` replaces `jwt_secret` and
   `password_salt`.  A file that exists is never touched.
3. `openbao-unseal` (root) initializes OpenBAO on the first run (one key
   share, the packages' single-node choice), writes the unseal key and root
   token to `openbao-keys/init.json` (0600), enables kv-v2 at `secret/`, and
   writes the server's token to `/etc/sysmanage/openbao-token`
   (root:sysmanage 0640).  It then checks every 15 seconds and unseals
   OpenBAO again after a restart of its container.  Nothing secret is
   logged.
4. `sysmanage` waits for the configuration, PostgreSQL and an unsealed
   OpenBAO (`wait_for.py services`), runs `sysmanage-migrate` (registry,
   shared, tenant chains, then the tenant fan-out), and starts
   `python -m backend.main`.  A failed migration still starts the server
   (banner), and `/etc/sysmanage/no-auto-migrate` turns migration off, as
   for the packages.  The first start applies the post-quantum new-install
   defaults; the data volume is the stack's own, so there is no shared
   `/var/lib/sysmanage/tls` to worry about.
5. `nginx` refuses to start without a certificate (the packages' rule: no
   certificate nobody chose).  It records `nginx -V` for the server
   (`SYSMANAGE_NGINX_V_FILE`, read by `backend/services/post_quantum.py`,
   since the server image has no nginx to ask), and adds agent mutual TLS
   (`agent-mtls.conf`) once the server has made its CA, with a reload.

## Restart button

The server image sets `SYSMANAGE_CONTAINER=1`.  `backend/services/
server_restart.py` then reports the helper as available, and a restart
request sends SIGTERM to uvicorn's main process two seconds after answering
(the worker's parent when there are several workers).  uvicorn shuts down
cleanly, `init: true` passes the exit on, and `restart: unless-stopped`
starts the container again, which migrates and starts the server.  The
command the UI shows is `docker compose restart sysmanage`.  Tests:
`tests/test_server_restart.py` (`TestContainer`).

## Building and trying it locally

```sh
docker buildx build -f container/Dockerfile --target server -t sysmanage-local:test --load .
docker buildx build -f container/Dockerfile --target nginx  -t sysmanage-nginx-local:test --load .
mkdir /tmp/smstack && cp container/compose.yaml container/.env.example container/setup.sh /tmp/smstack/
cd /tmp/smstack
export COMPOSE_PROJECT_NAME=smtest
./setup.sh                      # .env and secrets
# in .env: SYSMANAGE_IMAGE=sysmanage-local, SYSMANAGE_NGINX_IMAGE=sysmanage-nginx-local,
#          SYSMANAGE_VERSION=test, SYSMANAGE_HTTPS_PORT=18443, SYSMANAGE_HTTP_PORT=18081
./setup.sh --self-signed localhost
docker compose up -d
curl -k https://127.0.0.1:18443/api/health
docker compose down -v
```

The nginx stage compiles OpenSSL and runs build-nginx.sh's live
post-quantum check (about two minutes natively, much longer for arm64 under
QEMU).

## Moving the pinned versions

- **Bases** (`ARG PYTHON_IMAGE`, `NODE_IMAGE`, `DEBIAN_IMAGE`) and the
  **compose images** (postgres, openbao): pull the new tag and read the
  index digest with
  `docker buildx imagetools inspect <image:tag> --format '{{json .Manifest.Digest}}'`.
  OpenBAO follows the version the packages install
  (`installer/openbao/install-openbao-linux.sh`).
- **nginx, OpenSSL, PCRE2, zlib** move with the sysmanage-nginx packages
  (`installer/nginx-pq/pins`, `installer/bsd-python/pins`); nothing to do
  here.
- **Release tooling** (binfmt, BuildKit, cosign) are digests in the
  `container-images` job of `.github/workflows/build-and-release.yml`.

The OS-freshness audit does not know these bases yet.  Once
`build-targets.yaml` is free to edit, add a pinned channel so Debian 13's
end of life is checked, for example:

```yaml
  - id: server-container
    product: server
    kind: workflow
    title: Server container images (Debian base)
    pinned: true
    os: debian
    targets: ["13"]
```

(with a `sources:` entry pointing at the `container-images` job).

## The release job

The `container-images` job of `.github/workflows/build-and-release.yml`
builds and publishes the images.  It `needs: [release]`, like the `deploy-*`
jobs.  GHCR works with the workflow's own `GITHUB_TOKEN` (the job asks for
`packages: write` and `id-token: write`).  For Docker Hub add the secrets
`DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN` and the variable
`DOCKERHUB_NAMESPACE`; without them the job pushes to GHCR only and says so
in a warning.  It uses no GitHub Actions cache (a release build must not
restore what another run wrote), so each release builds the images from
scratch.

What it publishes per release: `<version>`, `<major.minor>` and (on a tag
push) `latest`, for linux/amd64 and linux/arm64, with BuildKit's SBOM and
provenance attestations, a keyless cosign signature on the index digest in
each registry, and the SBOMs attached to the GitHub release together with
`sysmanage-compose-<version>.tar.gz` (compose.yaml, setup.sh and an
.env.example pinned to that release) and its `.sha256` -- the download the
docs page tells operators to use.  Verify:

```sh
cosign verify ghcr.io/bceverly/sysmanage:<version> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp '^https://github.com/bceverly/sysmanage/.github/workflows/build-and-release.yml@refs/tags/v'
```

## Not covered (yet)

- Multi-tenancy, federation and the air-gap appliance: the stack is a
  single-tenant server.  The air-gap trees are served if present, but the
  appliance flow is the packages'.
- A Helm chart (a later phase).
- The agent: it manages the host it runs on and is not containerized.
