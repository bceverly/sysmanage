# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's nginx when nginx runs in another container (ROADMAP 28.26).

The compose stack's nginx writes its ``nginx -V`` to a shared volume and the
server image names that file in SYSMANAGE_NGINX_V_FILE, so the post-quantum
banner and the new-installation defaults see the nginx that really serves
the console instead of "no nginx here".
"""

import pytest

from backend.services import post_quantum

NGINX_V = (
    "nginx version: nginx/1.30.8\n"
    "built by gcc 14.2.0 (Debian 14.2.0-19)\n"
    "built with OpenSSL 3.5.10 27 Jan 2026\n"
    "TLS SNI support enabled\n"
)


@pytest.fixture
def no_local_nginx(monkeypatch):
    monkeypatch.setattr(post_quantum.shutil, "which", lambda _name: None)
    monkeypatch.setattr(post_quantum.os.path, "exists", lambda _path: False)
    monkeypatch.setattr(post_quantum, "_NGINX_CACHE", {})


def test_the_container_nginx_is_read_from_its_file(
    no_local_nginx, monkeypatch, tmp_path
):
    record = tmp_path / "nginx-V"
    record.write_text(NGINX_V, encoding="utf-8")
    monkeypatch.setenv(post_quantum.NGINX_V_FILE_ENV, str(record))
    assert post_quantum.server_nginx() == {
        "library": "OpenSSL 3.5.10",
        "capable": True,
    }


def test_an_old_library_in_the_file_is_not_capable(
    no_local_nginx, monkeypatch, tmp_path
):
    record = tmp_path / "nginx-V"
    record.write_text(NGINX_V.replace("3.5.10", "3.0.13"), encoding="utf-8")
    monkeypatch.setenv(post_quantum.NGINX_V_FILE_ENV, str(record))
    assert post_quantum.server_nginx()["capable"] is False


def test_no_variable_means_no_nginx_here(no_local_nginx, monkeypatch):
    monkeypatch.delenv(post_quantum.NGINX_V_FILE_ENV, raising=False)
    assert post_quantum.server_nginx() is None


def test_a_missing_file_means_no_nginx_here(no_local_nginx, monkeypatch, tmp_path):
    monkeypatch.setenv(post_quantum.NGINX_V_FILE_ENV, str(tmp_path / "absent"))
    assert post_quantum.server_nginx() is None
