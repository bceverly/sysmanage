# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The container image uses what the release already built (ROADMAP 28.38).

The release's container-images job lays out the amd64 / arm64 sysmanage-nginx
.debs and the built web console with container/release-inputs.sh and hands
them to container/Dockerfile as named build contexts, so the nginx image
compiles neither OpenSSL/nginx (an hour for arm64 under QEMU) nor the web
console again.  Proven locally on 2026-12-31 with the pinned BuildKit image
and the released 3.16.1.71 .debs: both platforms in 40 seconds, the arm64
binary byte-identical to the .deb's, the amd64 image serving the console and
negotiating X25519MLKEM768 (X25519 for a classical client).
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "container" / "release-inputs.sh"
DOCKERFILE = REPO / "container" / "Dockerfile"
WORKFLOW = REPO / ".github/workflows/build-and-release.yml"

needs_dpkg = pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("dpkg-deb") is None,
    reason="builds and unpacks .debs with dpkg-deb",
)


def _deb(directory, arch, machine, sha=True):
    """A minimal sysmanage-nginx .deb laid out as package-linux.sh makes it."""
    root = directory / f"root-{arch}"
    prefix = root / "usr/lib/sysmanage-nginx"
    (prefix / "sbin").mkdir(parents=True)
    (prefix / "libexec").mkdir()
    (prefix / "sbin/nginx").write_text("#!/bin/sh\n", encoding="utf-8")
    (prefix / "sbin/nginx").chmod(0o755)
    (prefix / "libexec/takeover.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (prefix / "SYSMANAGE-NGINX").write_text(
        f"nginx 1.30.9 aa\nopenssl 3.5.10 bb\nos Linux 6.0 {machine}\n",
        encoding="utf-8",
    )
    (root / "etc/sysmanage-nginx").mkdir(parents=True)
    (root / "etc/sysmanage-nginx/nginx.conf").write_text("x\n", encoding="utf-8")
    (root / "DEBIAN").mkdir()
    (root / "DEBIAN/control").write_text(
        "Package: sysmanage-nginx\nVersion: 1.0\nArchitecture: "
        f"{arch}\nMaintainer: t <t@example.org>\nDescription: t\n",
        encoding="utf-8",
    )
    out = directory / "debs"
    out.mkdir(exist_ok=True)
    deb = out / f"sysmanage-nginx_1.0_{arch}.deb"
    subprocess.run(  # noqa: S603 - fixed argv, test input
        ["dpkg-deb", "--root-owner-group", "-b", str(root), str(deb)],
        check=True,
        capture_output=True,
    )
    if sha:
        digest = subprocess.run(  # noqa: S603 - fixed argv, test input
            ["sha256sum", str(deb)], check=True, capture_output=True, text=True
        ).stdout.split()[0]
        Path(f"{deb}.sha256").write_text(f"{digest}  {deb.name}\n", encoding="utf-8")
    return deb


def _dist(directory):
    dist = directory / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (dist / "assets/app.js").write_text("1", encoding="utf-8")
    return dist


def _run(*args):
    return subprocess.run(  # noqa: S603 - fixed argv, test input
        ["sh", str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )


@needs_dpkg
def test_the_trees_and_the_console_are_laid_out_for_the_dockerfile(tmp_path):
    _deb(tmp_path, "amd64", "x86_64")
    _deb(tmp_path, "arm64", "aarch64")
    out = tmp_path / "out"
    result = _run(tmp_path / "debs", _dist(tmp_path), out)
    assert result.returncode == 0, result.stderr
    for arch in ("amd64", "arm64"):
        tree = out / "nginx-trees" / arch
        # Only the tree: no package files, no takeover.sh.
        assert [p.name for p in tree.iterdir()] == ["usr"]
        assert [p.name for p in (tree / "usr/lib").iterdir()] == ["sysmanage-nginx"]
        assert (tree / "usr/lib/sysmanage-nginx/sbin/nginx").is_file()
        assert not (tree / "usr/lib/sysmanage-nginx/libexec").exists()
    assert (out / "frontend-dist/index.html").is_file()
    assert (out / "frontend-dist/assets/app.js").is_file()
    assert "nginx 1.30.9 openssl 3.5.10 (aarch64)" in result.stdout


@needs_dpkg
def test_a_tree_filed_under_the_wrong_processor_is_refused(tmp_path):
    _deb(tmp_path, "amd64", "x86_64")
    _deb(tmp_path, "arm64", "x86_64")
    result = _run(tmp_path / "debs", _dist(tmp_path), tmp_path / "out")
    assert result.returncode == 1
    assert "filed as arm64 but its tree was built for 'x86_64'" in result.stderr


@needs_dpkg
def test_an_altered_package_is_refused(tmp_path):
    deb = _deb(tmp_path, "amd64", "x86_64")
    _deb(tmp_path, "arm64", "aarch64")
    with deb.open("ab") as handle:
        handle.write(b"\0")
    result = _run(tmp_path / "debs", _dist(tmp_path), tmp_path / "out")
    assert result.returncode == 1
    assert "does not match its .sha256" in result.stderr


@needs_dpkg
def test_a_missing_processor_or_console_is_refused(tmp_path):
    _deb(tmp_path, "amd64", "x86_64")
    result = _run(tmp_path / "debs", _dist(tmp_path), tmp_path / "out")
    assert result.returncode == 1
    assert "sysmanage-nginx_*_arm64.deb" in result.stderr
    empty = tmp_path / "empty"
    empty.mkdir()
    result = _run(tmp_path / "debs", empty, tmp_path / "out2")
    assert result.returncode == 1 and "no index.html" in result.stderr


def test_the_dockerfile_builds_from_source_unless_told_otherwise():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "ARG NGINX_TREE=nginx-build" in text
    assert "ARG FRONTEND=frontend" in text
    assert "FROM ${NGINX_TREE} AS nginx-tree" in text
    assert "FROM ${FRONTEND} AS frontend-out" in text
    assert (
        "COPY --from=nginx-trees /${TARGETARCH}/usr/lib/sysmanage-nginx"
        " /usr/lib/sysmanage-nginx" in text
    )
    assert "COPY --from=nginx-tree /usr/lib/sysmanage-nginx" in text
    assert "COPY --from=frontend-out /src/frontend/dist" in text


def test_the_release_feeds_the_nginx_image_what_it_built():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "container-images"
    ]
    steps = {s.get("name", ""): s for s in job["steps"]}
    names = {
        s["with"]["name"]
        for s in job["steps"]
        if "download-artifact" in s.get("uses", "")
    }
    assert names == {
        "sysmanage-nginx-linux-x86_64",
        "sysmanage-nginx-linux-aarch64",
        "release-frontend-build",
    }
    layout = steps["Lay out what the release built for the image build"]
    assert "container/release-inputs.sh" in layout["run"]
    for arg in (
        "--build-arg NGINX_TREE=nginx-release",
        "--build-context nginx-trees=",
        "--build-arg FRONTEND=frontend-release",
        "--build-context frontend-dist=",
    ):
        assert arg in layout["run"]
    build = steps["Build, attest and push (${{ matrix.name }})"]
    assert build["env"]["REUSE"] == "${{ steps.reuse.outputs.args }}"
    assert "$REUSE" in build["run"]
