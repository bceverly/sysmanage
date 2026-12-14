# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Print the post-quantum nginx include for the container image.

    python pq_snippet.py scripts/render_nginx_configs.py > agent-mtls-tls-group.conf

The include reports each connection's key exchange to the agents and
enforces "Refuse classical connections" from the flag file the server
writes.  Its lines have one source, ``PQ_SNIPPET`` in
scripts/render_nginx_configs.py, which also writes them into every
package's install script; this prints them with the Linux flag path
(/var/lib/sysmanage/tls/post-quantum-required), where the image mounts the
server's data volume.
"""

import importlib.util
import sys


def load(path: str):
    spec = importlib.util.spec_from_file_location("render_nginx_configs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: pq_snippet.py <scripts/render_nginx_configs.py>", file=sys.stderr)
        return 2
    render = load(argv[0])
    flag = render.pq_flag("ubuntu")
    lines = [line.replace("@PQ_FLAG@", flag) for line in render.PQ_SNIPPET]
    lines[0] = "# Written by the SysManage container image: post-quantum."
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
