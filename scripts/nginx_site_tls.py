# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the HTTPS server block's listen lines and certificate live
(render_nginx_configs.py).

Production, 2026-12-11: every upgrade of the Ubuntu package asked about
sysmanage-nginx.conf, because that conffile held two things that differ per
host -- the site's own certificate (certbot's paths) and the HTTP/2 form its
nginx needs (`http2 on;` from 1.25.1, the listen-line flag before).  Merging
by hand is how a site loses a setting.

So on platforms whose packages run the generated post-install block, the
packaged site file only INCLUDES two files beside the agent snippets:

  tls-listen.conf       the listen lines, rewritten by the package on every
                        install and upgrade for the nginx that is installed;
  tls-certificate.conf  the certificate, written ONCE (from the paths the site
                        file already names, on an upgrade) and then the
                        admin's: the package never changes it again.

Platforms without that block (OpenBSD, snap, Windows: no conffile prompts)
keep both inline.
"""

import posixpath
from typing import Dict

LISTEN_INLINE = """    # HTTP/2 on the listen line, not the `http2 on;` directive: that directive
    # only exists from nginx 1.25.1, and Ubuntu 24.04 ships 1.24, Debian 12
    # 1.22, RHEL 9 1.20 and Ubuntu 22.04 1.18 -- on every one of them
    # `nginx -t` failed with 'unknown directive "http2"' and nginx would not
    # start (found on a fresh Ubuntu 24.04 install, 2026-11-05).  This form
    # works on every nginx since 1.9.5; 1.25.1 and later only warn that it is
    # deprecated.
    listen 443 ssl http2;
    listen [::]:443 ssl http2;"""

LISTEN_INCLUDE = """    # Where nginx listens, with HTTP/2 in the form the installed nginx
    # understands (`http2 on;` from 1.25.1, the listen-line flag before it).
    # The package rewrites this file on every install and upgrade: do not
    # edit it, and this file never has to change when nginx does.
    include @LISTEN_SNIPPET@;"""

CERT_INLINE = """    # TLS.  The package does NOT generate these -- a certificate a package
    # manufactured for you is a certificate no client should trust, and an agent
    # that verifies certificates (the default) would refuse it anyway.  Install a
    # real one (certbot, acme.sh, or your own CA) at these paths, or point these
    # directives elsewhere.  nginx refuses to start until they exist, which is
    # the correct failure: a management console must not come up in cleartext
    # because a certificate was missing.
    ssl_certificate     @TLS_CERT@;
    ssl_certificate_key @TLS_KEY@;"""

CERT_INCLUDE = """    # TLS certificate: YOUR file.  The package creates it once (pointing at
    # @TLS_CERT@ and its key, or, on an upgrade, at the
    # certificate this file used to name) and never changes it again -- edit
    # it to use certbot's live directory, acme.sh or your own CA.  The package
    # does NOT generate a certificate: one a package manufactured is one no
    # agent would trust.  nginx refuses to start until it exists, which is the
    # correct failure: a management console must not come up in cleartext.
    include @CERT_SNIPPET@;"""

# The post-install shell that writes both files.  Runs before any `nginx -t`
# in the generated block: the site file includes them.  Never touches the
# positional parameters (a deb postinst's $1/$2 are still read after it).
PREFLIGHT_SNIPPETS = """# Where nginx listens (2026-12-11): `http2 on;` only when every nginx that
# may read this site has it (1.25.1+) -- a system nginx still serves it until
# sysmanage-nginx takes the ports -- else the listen-line flag, which every
# nginx since 1.9.5 reads.  No nginx yet: the form every nginx reads.
sm_h2=listen
for sm_bin in nginx '@SM_BIN@'; do
    command -v "$sm_bin" >/dev/null 2>&1 || continue
    sm_v=$("$sm_bin" -v 2>&1 | sed -n -E 's|.*nginx/([0-9]+)[.]([0-9]+)[.]([0-9]+).*|\\1 \\2 \\3|p')
    if [ -n "$sm_v" ] && echo "$sm_v" | awk '{ exit !($1 > 1 || ($1 == 1 && ($2 > 25 || ($2 == 25 && $3 >= 1)))) }'; then
        [ "$sm_h2" = old ] || sm_h2=on
    else
        sm_h2=old
    fi
done
mkdir -p "$(dirname '@LISTEN_SNIPPET@')"
if [ "$sm_h2" = on ]; then
    printf '%s\\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \\
        'listen 443 ssl;' 'listen [::]:443 ssl;' 'http2 on;' > '@LISTEN_SNIPPET@'
else
    printf '%s\\n' '# Written by the SysManage package (rewritten on upgrade): where nginx listens.' \\
        'listen 443 ssl http2;' 'listen [::]:443 ssl http2;' > '@LISTEN_SNIPPET@'
fi
# The certificate (2026-12-11): written ONCE, then the admin's.  An upgrade
# starts from the paths the site file names, so taking the packaged site file
# later keeps the site's own certificate.
sm_cert_re='s/^[[:space:]]*ssl_certificate[[:space:]]+([^;[:space:]]+);.*/\\1/p'
sm_key_re='s/^[[:space:]]*ssl_certificate_key[[:space:]]+([^;[:space:]]+);.*/\\1/p'
if [ ! -f '@CERT_SNIPPET@' ]; then
    sm_crt=$(sed -n -E "$sm_cert_re" '@CONF_PATH@' 2>/dev/null | head -n 1)
    sm_key=$(sed -n -E "$sm_key_re" '@CONF_PATH@' 2>/dev/null | head -n 1)
    if [ -z "$sm_crt" ] || [ -z "$sm_key" ]; then
        sm_crt='@TLS_CERT@'
        sm_key='@TLS_KEY@'
    fi
    mkdir -p "$(dirname '@CERT_SNIPPET@')"
    printf '%s\\n' '# Your TLS certificate for SysManage.  The package wrote this file once' \\
        '# and never changes it again: point these two lines at your certificate.' \\
        "ssl_certificate     $sm_crt;" "ssl_certificate_key $sm_key;" > '@CERT_SNIPPET@'
fi
sm_crt=$(sed -n -E "$sm_cert_re" '@CERT_SNIPPET@' 2>/dev/null | head -n 1)
sm_key=$(sed -n -E "$sm_key_re" '@CERT_SNIPPET@' 2>/dev/null | head -n 1)
[ -n "$sm_crt" ] || sm_crt='@TLS_CERT@'
[ -n "$sm_key" ] || sm_key='@TLS_KEY@'
"""


def snippet_paths(platform_values: Dict[str, str]) -> Dict[str, str]:
    """The two files, beside the agent mTLS snippet (outside its glob);
    none where the platform has no snippet directory (it keeps them inline)."""
    if "MTLS_SNIPPET" not in platform_values:
        return {}
    folder = posixpath.dirname(platform_values["MTLS_SNIPPET"])
    return {
        "LISTEN_SNIPPET": f"{folder}/tls-listen.conf",
        "CERT_SNIPPET": f"{folder}/tls-certificate.conf",
    }


def site_blocks(uses_includes: bool) -> Dict[str, str]:
    """The template's @LISTEN_BLOCK@ and @CERT_BLOCK@ for one platform."""
    if uses_includes:
        return {"LISTEN_BLOCK": LISTEN_INCLUDE, "CERT_BLOCK": CERT_INCLUDE}
    return {"LISTEN_BLOCK": LISTEN_INLINE, "CERT_BLOCK": CERT_INLINE}
