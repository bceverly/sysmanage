# syntax=docker/dockerfile:1.7
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# The SysManage server as container images (ROADMAP 28.26).  Two images come
# out of this one file, built from the repository root:
#
#   docker buildx build -f container/Dockerfile --target server -t sysmanage .
#   docker buildx build -f container/Dockerfile --target nginx  -t sysmanage-nginx .
#
#   server  the Python server, its migrations and the OpenBAO helpers; runs as
#           the unprivileged sysmanage account (uid 10001)
#   nginx   sysmanage-nginx (nginx with OpenSSL 3.5, for post-quantum key
#           exchange), the built web console and the same site configuration
#           the Debian/Ubuntu package installs; the only published port
#
# Every base is pinned by the digest of its multi-architecture index, so a
# rebuild gets the same bases on amd64 and arm64.  Nothing architecture-
# specific is copied in: the Python dependencies are installed from wheels
# only (each has amd64 and arm64 wheels) and nginx is compiled per platform
# by installer/nginx-pq/build-nginx.sh, the recipe of the sysmanage-nginx
# packages.  The web console is built once, on the build machine's own
# platform, because its output is the same everywhere.
#
# The release reuses what it already built (ROADMAP 28.38): with
#   --build-arg NGINX_TREE=nginx-release --build-context nginx-trees=DIR
# the nginx image takes sysmanage-nginx from DIR/<amd64|arm64>/usr/lib/
# sysmanage-nginx (the trees inside the release's own sysmanage-nginx .debs,
# already built and checked by build-nginx.sh) instead of compiling it again,
# and with
#   --build-arg FRONTEND=frontend-release --build-context frontend-dist=DIR
# it takes the web console from DIR (the release's build-frontend output)
# instead of running npm again.  Without them, as here by default, both are
# built from source, so a local build needs nothing but the repository.
#
# Moving a base: pull the new tag, read its index digest with
#   docker buildx imagetools inspect <image:tag> --format '{{json .Manifest.Digest}}'
# and change the matching ARG below.  The OS-freshness audit names the
# Debian release these are on (trixie, Debian 13).

ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG NODE_IMAGE=node:22-trixie-slim@sha256:8aab0e10f343ab58893adc2250a47ec2bd1d3bf0d255e2d971a3045abbaea4e1
ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
# Where nginx and the web console come from: the stages below that build
# them (default), or nginx-release / frontend-release (the release's own).
ARG NGINX_TREE=nginx-build
ARG FRONTEND=frontend

# --------------------------------------------------------------- web console
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund --loglevel=error
COPY frontend/ ./
RUN npm run build

# The release's build-frontend output (--build-context frontend-dist=DIR).
FROM scratch AS frontend-release
COPY --from=frontend-dist / /src/frontend/dist/

FROM ${FRONTEND} AS frontend-out

# ------------------------------------------------------ Python environment
FROM ${PYTHON_IMAGE} AS python-build
WORKDIR /opt/sysmanage
COPY requirements-lock.txt ./
COPY scripts/requirements_lock.py /usr/local/lib/sysmanage-build/requirements_lock.py
# Wheels only: a dependency that would have to be compiled here is one that
# has no wheel for some platform, and the build says so instead of quietly
# building it for one architecture.  Hash-pinned (ROADMAP 28.28): pip takes
# requirements-lock.txt's exact versions with --require-hashes, then every
# downloaded file is held to BOTH its SHA-256 and its SHA-512 (pip accepts a
# file matching either) before the offline install.
RUN python -m venv .venv \
    && .venv/bin/pip download --no-cache-dir --disable-pip-version-check \
        --only-binary=:all: --require-hashes -d /tmp/wheels -r requirements-lock.txt \
    && python -I /usr/local/lib/sysmanage-build/requirements_lock.py verify \
        /tmp/wheels requirements-lock.txt \
    && .venv/bin/pip install --no-cache-dir --disable-pip-version-check \
        --require-hashes --no-index --find-links /tmp/wheels -r requirements-lock.txt \
    && rm -rf /tmp/wheels

# --------------------------------------------------------------- the server
FROM ${PYTHON_IMAGE} AS server
LABEL org.opencontainers.image.title="SysManage server" \
      org.opencontainers.image.description="SysManage server: the API, the agent connection and the migrations" \
      org.opencontainers.image.source="https://github.com/bceverly/sysmanage" \
      org.opencontainers.image.url="https://sysmanage.org" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/sysmanage/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    SYSMANAGE_CONTAINER=1 \
    SYSMANAGE_HOME=/opt/sysmanage \
    SYSMANAGE_USER=sysmanage \
    SYSMANAGE_CONFIG=/etc/sysmanage/sysmanage.yaml \
    SYSMANAGE_LOG_DIR=/var/log/sysmanage \
    SYSMANAGE_NGINX_V_FILE=/run/sysmanage-nginx/nginx-V \
    SYSMANAGE_PROXY_AUTH_FILE=/run/sysmanage-nginx/agent-mtls-proxy-auth.conf
# The service account, and the directories as the packages lay them out:
# root owns the configuration (the server reads it through its group), the
# server owns only what it writes.  A named volume starts as a copy of the
# directory it is mounted on, owners and modes included, in whichever
# container mounts it first -- so a directory both images mount has the same
# owner in both (10001 the server's, 10101 nginx's).
RUN groupadd --system --gid 10001 sysmanage \
    && useradd --system --uid 10001 --gid sysmanage --home-dir /nonexistent \
        --no-create-home --shell /usr/sbin/nologin sysmanage \
    && install -d -o root -g sysmanage -m 0750 /etc/sysmanage \
    && install -d -o sysmanage -g sysmanage -m 0755 /etc/sysmanage/certs \
        /var/lib/sysmanage /var/lib/sysmanage/modules /var/lib/sysmanage/tls \
        /var/log/sysmanage \
    && install -d -o root -g root -m 0700 /var/lib/openbao-keys \
    && install -d -o 10101 -g 10101 -m 0755 /run/sysmanage-nginx
COPY --from=python-build /opt/sysmanage/.venv /opt/sysmanage/.venv
WORKDIR /opt/sysmanage
COPY alembic.ini requirements-prod.txt ./
COPY alembic/ alembic/
COPY backend/ backend/
COPY scripts/ scripts/
COPY --chmod=0755 container/server/entrypoint.sh /usr/local/bin/sysmanage-entrypoint
COPY --chmod=0755 container/server/openbao-unseal.sh /usr/local/bin/sysmanage-openbao-unseal
COPY --chmod=0755 scripts/sysmanage-migrate /usr/local/bin/sysmanage-migrate
COPY container/server/config_init.py container/server/wait_for.py /usr/local/lib/sysmanage-container/
RUN printf '#!/bin/sh\nexec python /usr/local/lib/sysmanage-container/config_init.py "$@"\n' \
        > /usr/local/bin/sysmanage-config-init \
    && chmod 0755 /usr/local/bin/sysmanage-config-init
USER 10001:10001
# The server listens on loopback 8080 only; nginx, whose network it shares
# in the compose stack, is the one listener anybody can reach.
HEALTHCHECK --interval=30s --timeout=10s --start-period=300s --retries=3 \
    CMD ["python", "/usr/local/lib/sysmanage-container/wait_for.py", "health"]
ENTRYPOINT ["/usr/local/bin/sysmanage-entrypoint"]
CMD ["serve"]

# ------------------------------------------------- the post-quantum snippet
# The nginx include that reports each connection's key exchange and enforces
# "Refuse classical connections", rendered from its one source
# (scripts/render_nginx_configs.py) for the Linux paths.
FROM ${PYTHON_IMAGE} AS pq-snippet
COPY scripts/render_nginx_configs.py scripts/nginx_site_tls.py scripts/nginx_proxy_auth.py /src/scripts/
COPY container/nginx/pq_snippet.py /src/container/nginx/
RUN mkdir /out && python /src/container/nginx/pq_snippet.py \
        /src/scripts/render_nginx_configs.py > /out/agent-mtls-tls-group.conf

# --------------------------------------------------------- sysmanage-nginx
FROM ${DEBIAN_IMAGE} AS nginx-build
COPY installer/nginx-pq/build-nginx.sh installer/nginx-pq/pins installer/nginx-pq/configure-args.sh /build/installer/nginx-pq/
COPY installer/bsd-python/pins /build/installer/bsd-python/pins
# The packages' recipe, unchanged: pinned sources refused unless their
# SHA-256 matches, a binary that links only the C library, and a live check
# that it negotiates X25519MLKEM768 before anything is kept.
RUN sh /build/installer/nginx-pq/build-nginx.sh /build/sysmanage-nginx.tar.gz

# The release's sysmanage-nginx tree for this platform (--build-context
# nginx-trees=DIR, one DIR/<arch> per platform), as its .deb installs it.
FROM scratch AS nginx-release
ARG TARGETARCH
COPY --from=nginx-trees /${TARGETARCH}/usr/lib/sysmanage-nginx /usr/lib/sysmanage-nginx

FROM ${NGINX_TREE} AS nginx-tree

FROM ${DEBIAN_IMAGE} AS nginx
LABEL org.opencontainers.image.title="SysManage nginx" \
      org.opencontainers.image.description="nginx with OpenSSL 3.5 (post-quantum key exchange) serving the SysManage console and API" \
      org.opencontainers.image.source="https://github.com/bceverly/sysmanage" \
      org.opencontainers.image.url="https://sysmanage.org" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
# openssl: only for `self-signed` and the certificate checks in the
# entrypoint; nginx carries its own OpenSSL 3.5, linked in.
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10101 sysmanage-nginx \
    && useradd --system --uid 10101 --gid sysmanage-nginx --home-dir /nonexistent \
        --no-create-home --shell /usr/sbin/nologin sysmanage-nginx \
    && install -d -o sysmanage-nginx -g sysmanage-nginx -m 0755 \
        /var/lib/sysmanage-nginx /var/log/sysmanage-nginx /etc/sysmanage/nginx \
        /run/sysmanage-nginx \
    && install -d -o sysmanage-nginx -g sysmanage-nginx -m 0700 /etc/sysmanage/tls \
    && install -d -m 0755 /etc/sysmanage-nginx/sites \
    && install -d -o 10001 -g 10001 -m 0755 /var/lib/sysmanage /etc/sysmanage/certs
COPY --from=nginx-tree /usr/lib/sysmanage-nginx /usr/lib/sysmanage-nginx
COPY container/nginx/nginx.conf /etc/sysmanage-nginx/nginx.conf
# The Debian/Ubuntu package's site, byte for byte: the same paths exist here.
COPY installer/ubuntu/sysmanage-nginx.conf /etc/sysmanage-nginx/sites/sysmanage.conf
COPY --chown=sysmanage-nginx:sysmanage-nginx container/nginx/tls-listen.conf \
     container/nginx/tls-certificate.conf /etc/sysmanage/nginx/
COPY --from=pq-snippet --chown=sysmanage-nginx:sysmanage-nginx \
     /out/agent-mtls-tls-group.conf /etc/sysmanage/nginx/
COPY --from=frontend-out /src/frontend/dist /opt/sysmanage/frontend/dist
COPY --chmod=0755 container/nginx/entrypoint.sh /usr/local/bin/sysmanage-nginx-entrypoint
USER 10101:10101
EXPOSE 80 443
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["/usr/local/bin/sysmanage-nginx-entrypoint", "health"]
STOPSIGNAL SIGQUIT
ENTRYPOINT ["/usr/local/bin/sysmanage-nginx-entrypoint"]
CMD ["serve"]
