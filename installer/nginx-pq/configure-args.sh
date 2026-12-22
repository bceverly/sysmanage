# shellcheck shell=sh
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
#
# The nginx configure arguments every sysmanage-nginx build shares, native
# (build-nginx.sh) and cross (build-nginx-cross.sh), so the two can never
# build different nginxes.  Sourced by sh after PREFIX, LOGS and STATE are
# set; sets NGINX_ARGS (a word list without spaces).
#
# What SysManage's configuration uses (installer/nginx/sysmanage-nginx.conf
# .template) and no more: SSL, HTTP/2, the proxy and the default HTTP
# modules.  No basic auth (it would link libcrypt), no mail, no stream.
# The configuration is not built in: the service runs
# `nginx -c <its nginx.conf>`, which the package provides.

# shellcheck disable=SC2034  # read by the scripts that source this one
NGINX_ARGS="
--prefix=$PREFIX
--sbin-path=$PREFIX/sbin/nginx
--conf-path=$PREFIX/conf/nginx.conf
--error-log-path=$LOGS/error.log
--http-log-path=$LOGS/access.log
--pid-path=$STATE/nginx.pid
--lock-path=$STATE/nginx.lock
--http-client-body-temp-path=$STATE/client_body
--http-proxy-temp-path=$STATE/proxy
--http-fastcgi-temp-path=$STATE/fastcgi
--http-uwsgi-temp-path=$STATE/uwsgi
--http-scgi-temp-path=$STATE/scgi
--with-threads
--with-http_ssl_module
--with-http_v2_module
--with-http_realip_module
--without-http_auth_basic_module
--without-mail_pop3_module
--without-mail_imap_module
--without-mail_smtp_module
"
