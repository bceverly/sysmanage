# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Run a command (the Playwright suite) against an isolated SysManage stack.

`make test-e2e` must never write into, or stop, the developer's own server:
it used to run single-tenant against /etc/sysmanage.yaml (writing its test
user into whatever database that resolved to) and killed whatever listened
on 8080 and 3000.  This brings up the throwaway stack the Selenium suite
uses (tests/ui/ui_stack.py: its own PostgreSQL, a config written from
scratch, its own ports on 127.0.0.1), runs the command with the stack's
addresses in its environment, and tears down exactly what it started --
the database is dropped and the generated config deleted -- whether the
command passes, fails or is interrupted.

Usage (from the repository root):
    python -m tests.ui.e2e_run [--cwd frontend] -- npm run test:e2e

The command sees:
    PLAYWRIGHT_BASE_URL    the stack's WebUI (playwright.config.ts baseURL)
    SYSMANAGE_E2E_DB_URL   the throwaway database (scripts/e2e_test_user.py)
    SYSMANAGE_E2E_PYTHON   this interpreter, for the suite's global teardown

The stack is load-harness instance 41 (SYSMANAGE_E2E_STACK_INSTANCE), so it
runs beside the dev server, a load stack and the Selenium suite (40).
"""

import argparse
import os
import signal
import subprocess  # nosec B404  # argv list from the Makefile, no shell
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTANCE = os.environ.get("SYSMANAGE_E2E_STACK_INSTANCE", "41")


def _exit_on_signal(signum, _frame):
    """Turn SIGTERM/SIGHUP into SystemExit so the teardown still runs."""
    raise SystemExit(128 + signum)


def main(argv=None):
    """Start the stack, run the command, stop the stack; the command's
    exit status is returned."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--cwd", default=".", help="directory to run the command in")
    parser.add_argument(
        "--seed", action="store_true", help="add the Selenium suite's demo host"
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command given (put it after --)")

    signal.signal(signal.SIGTERM, _exit_on_signal)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _exit_on_signal)

    # Imported here: ui_stack binds tests/load/stack.py to an instance.
    from tests.ui.ui_stack import UIStack  # pylint: disable=import-outside-toplevel

    stack = UIStack(instance=INSTANCE, webui="preview", seed=args.seed)
    # Passkeys need a host name, not an IP, as the relying party: the
    # passkey spec opens the console as http://localhost:<port> (a secure
    # context; its browser maps localhost to 127.0.0.1), so the server's
    # public address says the same.  Every other spec keeps 127.0.0.1.
    os.environ.setdefault(
        "LOAD_WEBUI_PUBLIC_URL", stack.base_url.replace("127.0.0.1", "localhost", 1)
    )
    try:
        print(
            f"[e2e] starting the isolated stack (instance {INSTANCE}) ...", flush=True
        )
        stack.start()
        print(f"[e2e] WebUI {stack.base_url}, API {stack.api_url}", flush=True)
        env = dict(os.environ)
        env.update(
            PLAYWRIGHT_BASE_URL=stack.base_url,
            SYSMANAGE_E2E_DB_URL=stack.db_url,
            SYSMANAGE_E2E_PYTHON=sys.executable,
        )
        result = subprocess.run(  # nosec B603  # argv from the Makefile
            command, cwd=REPO / args.cwd, env=env, check=False
        )
        return result.returncode
    finally:
        print("[e2e] stopping the isolated stack (database dropped) ...", flush=True)
        stack.stop()


if __name__ == "__main__":
    sys.exit(main())
