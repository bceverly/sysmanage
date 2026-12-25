#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
OpenBAO installation script for sysmanage development environment.
Automatically detects platform and installs OpenBAO accordingly.
"""

import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import zipfile

import requests
from openbao_pins import digest_matches

# Pinned, known-good OpenBAO version, the only one this script installs: its
# archives' SHA-256 are pinned in installer/openbao/bao-sha256.txt, and on
# OpenBSD, where the prebuilt is version-sensitive (pinsyscalls/W^X), v2.5.4 is
# the release verified to run (scripts/verify-openbao-openbsd.sh).
_PINNED_VERSION = "v2.5.4"


def safe_extract(tar, path):
    """Safely extract tar file, preventing path traversal attacks."""

    def is_within_directory(directory, target):
        abs_directory = os.path.abspath(directory)
        abs_target = os.path.abspath(target)
        prefix = os.path.commonpath([abs_directory, abs_target])
        return prefix == abs_directory

    def safe_members(tar):
        for member in tar.getmembers():
            if is_within_directory(path, os.path.join(path, member.name)):
                yield member

    tar.extractall(path, members=safe_members(tar))


def detect_platform():
    """Detect the current platform and return appropriate OpenBAO binary info."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    # Map Python's machine names to OpenBAO's naming convention
    if machine in ["x86_64", "amd64"]:
        arch = "amd64"
    elif machine in ["aarch64", "arm64"]:
        arch = "arm64"
    elif machine in ["armv7l", "armv6l"]:
        arch = "arm"
    else:
        arch = machine

    if system == "linux":
        return f"linux_{arch}"
    elif system == "darwin":
        return f"darwin_{arch}"
    elif system == "windows":
        return f"windows_{arch}"
    elif system == "freebsd":
        return f"freebsd_{arch}"
    elif system == "openbsd":
        return f"openbsd_{arch}"
    elif system == "netbsd":
        return f"netbsd_{arch}"
    else:
        raise ValueError(f"Unsupported platform: {system}_{arch}")


def _bao_on_path():
    """True when ``bao version`` runs from PATH."""
    try:
        result = subprocess.run(
            ["bao", "version"], capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            print(f"OpenBAO already installed: {result.stdout.strip()}")
            return True
    except FileNotFoundError:
        _ = None  # empty-except: failure here is non-fatal
    return False


def _common_bao_paths(system, binary_name):
    """Where OpenBAO is commonly installed on ``system``."""
    if system == "windows":
        # Windows-specific paths to check
        return [
            os.path.join(
                os.path.expanduser("~"), "AppData", "Local", "bin", binary_name
            ),
            os.path.join(os.path.expanduser("~"), "bin", binary_name),
            os.path.join("C:", "Program Files", "OpenBAO", binary_name),
            os.path.join("C:", "Program Files (x86)", "OpenBAO", binary_name),
        ]
    # Unix-like systems
    return [
        os.path.join(os.path.expanduser("~"), ".local", "bin", binary_name),
        os.path.join("/usr", "local", "bin", binary_name),
        os.path.join("/opt", "openbao", "bin", binary_name),
    ]


def _bao_works_at(path, system):
    """True when the executable at ``path`` answers ``version``."""
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return False
    try:
        result = subprocess.run(
            [path, "version"], capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            return False
        print(f"OpenBAO already installed at {path}: {result.stdout.strip()}")
        # Add to PATH hint if not already accessible
        if system == "windows":
            parent_dir = os.path.dirname(path)
            print(f"Note: Add {parent_dir} to your PATH to use 'bao' command globally")
        return True
    except Exception:
        return False


def check_openbao_installed():
    """Check if OpenBAO is already installed and accessible."""
    # Check if 'bao' is in PATH
    if _bao_on_path():
        return True

    # Check common installation locations based on platform
    system = platform.system().lower()
    binary_name = "bao.exe" if system == "windows" else "bao"

    return any(
        _bao_works_at(path, system) for path in _common_bao_paths(system, binary_name)
    )


def check_openbao_at_path(install_path):
    """Check if OpenBAO is installed at a specific path."""
    binary_name = "bao.exe" if platform.system().lower() == "windows" else "bao"
    binary_path = os.path.join(install_path, binary_name)

    if os.path.exists(binary_path):
        try:
            result = subprocess.run(
                [binary_path, "version"], capture_output=True, text=True, check=False
            )
            if result.returncode == 0:
                print(f"OpenBAO installed at {binary_path}: {result.stdout.strip()}")
                return True
        except Exception:  # noqa: BLE001
            _ = None  # empty-except: failure here is non-fatal
    return False


def _install_via_brew():
    """macOS: install OpenBAO with Homebrew."""
    print("Attempting to install OpenBAO via Homebrew...")
    result = subprocess.run(
        ["brew", "install", "openbao"], capture_output=True, text=True, check=False
    )
    if result.returncode == 0:
        print("OpenBAO installed successfully via Homebrew!")
        return True
    print(f"Homebrew installation failed: {result.stderr}")
    return False


def _install_via_freebsd_pkg():
    """FreeBSD: install OpenBAO with pkg."""
    print("Attempting to install OpenBAO via pkg...")
    result = subprocess.run(
        ["sudo", "pkg", "install", "-y", "openbao"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        print("OpenBAO installed successfully via pkg!")
        return True
    print(f"pkg installation failed: {result.stderr}")
    return False


def _install_previous_build():
    """Install a working bao left in .build/ by an earlier source build.

    True when it was installed; False when there is none or it does not work.
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    project_dir = os.path.dirname(script_dir)
    built_binary = os.path.join(project_dir, ".build", "openbao", "bin", "bao")

    if not os.path.exists(built_binary):
        return False
    print(f"Found previously built OpenBAO binary: {built_binary}")
    try:
        # Test if the binary works
        result = subprocess.run(
            [built_binary, "version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            print("Previous build exists but doesn't work properly")
            print("Will offer to rebuild...")
            return False
        print("Previous build is working! Installing to local bin...")
        # Install to user's local bin
        install_path = os.path.expanduser("~/.local/bin")
        os.makedirs(install_path, exist_ok=True)
        target_path = os.path.join(install_path, "bao")
        shutil.copy2(built_binary, target_path)
        # 0o755 -- installed bao binary in ~/.local/bin.
        # CodeQL ``py/overly-permissive-file`` FP: an
        # executable that no other user can read is no
        # use to anyone on a multi-user box, and these
        # are user-bin installs (not setuid).
        # nosemgrep: insecure-file-permissions -- a binary installed into the developer's bin directory must be executable by them; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod(
            target_path, 0o755
        )  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        print(f"OpenBAO installed to: {target_path}")
        print("Add ~/.local/bin to your PATH if not already done")
        return True
    except Exception as e:
        print(f"Previous build exists but failed to test: {e}")
        print("Will offer to rebuild...")
        return False


def _link_vault_netbsd():
    """NetBSD: symlink bao to vault for compatibility, via sudo."""
    try:
        subprocess.run(
            ["sudo", "ln", "-sf", "/usr/pkg/bin/vault", "/usr/pkg/bin/bao"],
            capture_output=True,
            text=True,
            check=False,
        )
        print("Created 'bao' symlink to vault for compatibility")
    except Exception:  # noqa: BLE001
        _ = None  # empty-except: failure here is non-fatal


def _link_vault_openbsd():
    """OpenBSD: symlink bao to vault for compatibility, via doas if present."""
    if not shutil.which("doas"):
        return
    try:
        subprocess.run(
            [
                "doas",
                "ln",
                "-sf",
                "/usr/local/bin/vault",
                "/usr/local/bin/bao",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        print("Created 'bao' symlink to vault for compatibility")
    except Exception:  # noqa: BLE001
        pass


def _warn_if_old_go():
    """OpenBSD: say so when the installed Go predates what OpenBAO prefers."""
    try:
        result = subprocess.run(
            ["go", "version"], capture_output=True, text=True, check=False
        )
        if result.returncode != 0:
            return
        version_output = result.stdout.strip()
        # Extract version number (e.g., "go version go1.24.1 openbsd/amd64" -> "1.24.1")
        version_match = re.search(r"go(\d+\.\d+\.\d+)", version_output)
        if not version_match:
            return
        current_version = version_match.group(1)
        print(f"Found Go version: {current_version}")

        # Check if version is at least 1.24.6 (list order compares
        # major, then minor, then patch)
        version_parts = [int(x) for x in current_version.split(".")]
        required_parts = [1, 24, 6]

        if version_parts < required_parts:
            print(
                f"Note: Latest OpenBAO prefers Go 1.24.6+, but trying with {current_version}"
            )
            print("Will attempt to build an older compatible version...")
    except Exception as e:
        print(f"Could not check Go version: {e}")
        print("Continuing with build attempt...")


# The source-build path of the two BSDs without an OpenBAO package.  They differ
# only in these values: how a missing tool is installed, which make re-runs the
# setup, whether a Note about vault.enabled follows, whether the Go version is
# checked, how vault is symlinked, and whether a failed build fails the setup.
_BSD_SOURCE_BUILD = {
    "netbsd": {
        "label": "NetBSD",
        "installer": "pkgin install",
        "rerun": "gmake install-dev",
        "optional_note": True,
        "check_go_version": False,
        "link_vault": _link_vault_netbsd,
        "exit_on_build_failure": False,
    },
    "openbsd": {
        "label": "OpenBSD",
        "installer": "doas pkg_add",
        "rerun": "make install-dev",
        "optional_note": False,
        "check_go_version": True,
        "link_vault": _link_vault_openbsd,
        "exit_on_build_failure": True,
    },
}

# (command, what it is needed for, name in the install hint)
_BUILD_TOOLS = [
    ("go", "Go is required to build OpenBAO from source.", "Go"),
    ("git", "Git is required to download OpenBAO source.", "Git"),
    ("gmake", "GNU make is required to build OpenBAO from source.", "GNU make"),
]


def _build_tool_missing(tool, config):
    """True (after telling the user how to install it) when ``tool`` is absent."""
    command, needed_for, name = tool
    if shutil.which(command):
        return False
    print(needed_for)
    print("")
    print(f"Install {name} with:")
    print(f"  {config['installer']} {command}")
    print("")
    print(f"Then re-run: {config['rerun']}")
    if config["optional_note"]:
        print("")
        print(
            "Note: OpenBAO is optional - the system works without it (vault.enabled=false)"
        )
    return True


def _build_tools_ready(config):
    """True when go, git and gmake are all present."""
    if _build_tool_missing(_BUILD_TOOLS[0], config):
        return False
    # Check Go version and warn if potentially incompatible
    if config["check_go_version"]:
        _warn_if_old_go()
    return not any(_build_tool_missing(tool, config) for tool in _BUILD_TOOLS[1:])


def _skip_source_build(interrupted=False):
    """Tell the user the source build was skipped; always False."""
    print(("\n" if interrupted else "") + "Skipping OpenBAO build.")
    print("The development environment will work fine with vault.enabled=false")
    return False


def _offer_source_build(exit_on_failure):
    """Ask, then run scripts/build-openbao.sh."""
    try:
        response = input("Build OpenBAO from source? [y/N]: ").strip().lower()
        if response not in ["y", "yes"]:
            return _skip_source_build()
        print("Building OpenBAO from source...")

        # Run the build script
        build_script = os.path.join(os.path.dirname(__file__), "build-openbao.sh")
        result = subprocess.run(
            ["sh", build_script], capture_output=False, text=True, check=False
        )

        if result.returncode == 0:
            print("OpenBAO built and installed successfully!")
            return True
        print("Build failed. You can try building manually or use vault.enabled=false")
        if exit_on_failure:
            sys.exit(1)  # Exit with error code to fail make install-dev
        return False
    except (KeyboardInterrupt, EOFError):
        return _skip_source_build(interrupted=True)


def _install_on_source_bsd(system):
    """NetBSD/OpenBSD: reuse what is there, else offer to build from source."""
    config = _BSD_SOURCE_BUILD[system]
    print(f"{config['label']} detected - checking for existing installations...")

    # Check if OpenBAO is already installed manually
    if shutil.which("bao"):
        print("OpenBAO (bao) found in PATH!")
        return True

    # Check if we have a previously built binary in the project
    if _install_previous_build():
        return True

    # Check if vault is already installed
    if shutil.which("vault"):
        print("HashiCorp Vault found in PATH!")
        print("Note: You can use 'vault' instead of 'bao' for development")
        # Try to create symlink for compatibility if we have privileges
        config["link_vault"]()
        return True

    # Neither BSD has OpenBAO in packages - offer to build from source
    print(f"OpenBAO is not available in {config['label']} packages.")
    print("Would you like to build OpenBAO from source? This requires Go and Git.")
    print("(This will take 5-10 minutes depending on your system)")
    print("")

    # Check for required dependencies first
    if not _build_tools_ready(config):
        return False
    return _offer_source_build(config["exit_on_build_failure"])


_PACKAGE_INSTALLERS = {
    "darwin": _install_via_brew,  # Try Homebrew on macOS
    "freebsd": _install_via_freebsd_pkg,  # Try pkg on FreeBSD
    "netbsd": lambda: _install_on_source_bsd("netbsd"),
    "openbsd": lambda: _install_on_source_bsd("openbsd"),
}


def install_via_package_manager():
    """Try to install OpenBAO via platform-specific package managers."""
    system = platform.system().lower()
    installer = _PACKAGE_INSTALLERS.get(system)
    if installer is None:
        return False

    try:
        return installer()
    except FileNotFoundError:
        print(f"Package manager not found for {system}")

    return False


def _to_tar_arch(a):
    """OpenBAO's tarball arch names (x86_64/armv6) for the Go-style ones."""
    return {"amd64": "x86_64", "arm": "armv6"}.get(a, a)


def _candidate_filenames(platform_str, ver_clean):
    """The release files to try for ``platform_str``, in order of preference.

    Tarballs use capitalized OS (Linux/Darwin/Freebsd/Windows) and x86_64/armv6;
    .deb/.rpm packages use lowercase os and amd64/arm64.
    """
    arch = platform_str.split("_", 1)[1]  # e.g. amd64, arm64, arm, ppc64le
    tar_arch = _to_tar_arch(arch)

    if platform_str.startswith("windows"):
        return [f"bao_{ver_clean}_Windows_{tar_arch}.zip"]
    if platform_str.startswith("freebsd"):
        return [f"bao_{ver_clean}_Freebsd_{tar_arch}.tar.gz"]
    if platform_str.startswith("darwin"):
        return [f"bao_{ver_clean}_Darwin_{tar_arch}.tar.gz"]
    if platform_str.startswith("openbsd"):
        return [f"bao_{ver_clean}_Openbsd_{tar_arch}.tar.gz"]
    if platform_str.startswith("linux"):
        return [
            # Prefer the static tarball first -- works without sudo and on any distro.
            f"bao_{ver_clean}_Linux_{tar_arch}.tar.gz",
            # Fall back to distro packages if the tarball install fails.
            f"openbao_{ver_clean}_linux_{arch}.deb",
            f"openbao_{ver_clean}_linux_{arch}.rpm",
        ]
    return []


def _download_one(download_url, file_path, filename):
    """Download one release file; True when it arrived and matches its pin."""
    # Validate URL to ensure it's from official OpenBAO releases
    parsed_url = urllib.parse.urlparse(download_url)
    if not (
        parsed_url.scheme in ["https"]
        and parsed_url.netloc == "github.com"
        and "/openbao/openbao/releases/download/" in parsed_url.path
    ):
        raise ValueError("Invalid download URL - not from official OpenBAO releases")

    # Use requests library for better security
    response = requests.get(download_url, timeout=30, stream=True)
    response.raise_for_status()

    with open(file_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=8192):
            f.write(chunk)
    print("Download completed successfully!")
    if not digest_matches(file_path, filename):
        os.unlink(file_path)
        return False
    return True


def _download_first_available(base_url, possible_filenames, temp_dir):
    """The path of the first candidate that downloads and verifies, or None."""
    for filename in possible_filenames:
        download_url = f"{base_url}/{filename}"
        file_path = os.path.join(temp_dir, filename)

        print(f"Trying: {download_url}")
        try:
            if _download_one(download_url, file_path, filename):
                return file_path
        except Exception as e:
            print(f"Failed: {e}")
    return None


def _binary_name():
    """bao, or bao.exe on Windows."""
    return "bao.exe" if platform.system().lower() == "windows" else "bao"


def _copy_to_home_bin(binary_path, binary_name, install_path):
    """After a PermissionError: try ~/bin instead; True when that worked."""
    alt_path = os.path.normpath(os.path.expanduser("~/bin"))
    if alt_path == install_path:
        return False
    print(f"Trying alternative location: {alt_path}")
    try:
        os.makedirs(alt_path, exist_ok=True)
        alt_target = os.path.join(alt_path, binary_name)
        shutil.copy2(binary_path, alt_target)
        print(f"OpenBAO installed to: {alt_target}")
        print(f"Add {alt_path} to your PATH to use 'bao' command")
        return True
    except Exception as e2:
        print(f"Alternative location also failed: {e2}")
        return False


def _install_from_zip(downloaded_file, temp_dir):
    """Install bao from a release .zip (Windows)."""
    # Extract only the binary (named 'bao' or 'bao.exe', at the archive
    # root), never the whole archive: nothing else in it is needed, and no
    # other member name can reach the file system.
    binary_name = _binary_name()
    binary_path = os.path.join(temp_dir, binary_name)
    with zipfile.ZipFile(downloaded_file, "r") as zip_ref:
        if binary_name not in zip_ref.namelist():
            print(f"Binary {binary_name} not found in downloaded archive")
            return False
        zip_ref.extract(binary_name, temp_dir)

    if not os.path.exists(binary_path):
        print(f"Binary {binary_name} not found in downloaded archive")
        return False

    # Make binary executable (Unix-like systems)
    if platform.system().lower() != "windows":
        # nosemgrep: insecure-file-permissions -- owner-only executable mode for the downloaded binary
        os.chmod(
            binary_path, 0o700
        )  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions

    # Install to appropriate location
    install_path = get_install_path()
    if not install_path:
        print("Could not determine appropriate installation path")
        return False
    target_path = os.path.join(install_path, binary_name)
    print(f"Attempting to install to: {target_path}")
    try:
        # Ensure the directory exists
        os.makedirs(install_path, exist_ok=True)
        shutil.copy2(binary_path, target_path)
        print(f"OpenBAO installed to: {target_path}")
        return True
    except PermissionError as e:
        print(f"Permission denied installing to {install_path}: {e}")
        print("You may need to run with appropriate privileges or install manually")
        # Try alternative location
        return _copy_to_home_bin(binary_path, binary_name, install_path)


def _install_from_tarball(downloaded_file, temp_dir):
    """Install bao from a release .tar.gz (Linux, macOS and the BSDs)."""
    # Extract the binary from tar.gz (used by FreeBSD)
    with tarfile.open(downloaded_file, "r:gz") as tar_ref:
        # Safe extraction to prevent path traversal attacks
        safe_extract(tar_ref, temp_dir)

    # Find the binary (should be named 'bao' or 'bao.exe')
    binary_name = _binary_name()
    binary_path = os.path.join(temp_dir, binary_name)

    if not os.path.exists(binary_path):
        print(f"Binary {binary_name} not found in downloaded archive")
        return False

    # Make binary executable (Unix-like systems).  0o755 --
    # standard executable permissions.  CodeQL flags this
    # as ``py/overly-permissive-file`` (world-readable);
    # see the ~/.local/bin chmod block earlier for the FP
    # rationale.
    if platform.system().lower() != "windows":
        # nosemgrep: insecure-file-permissions -- a binary installed into the developer's bin directory must be executable by them; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod(
            binary_path, 0o755
        )  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions

    # Install to appropriate location
    install_path = get_install_path()
    if not install_path:
        print("Could not determine appropriate installation path")
        return False
    target_path = os.path.join(install_path, binary_name)
    try:
        shutil.copy2(binary_path, target_path)
        print(f"OpenBAO installed to: {target_path}")
        return True
    except PermissionError:
        print(f"Permission denied installing to {install_path}")
        print("You may need to run with appropriate privileges or install manually")
        return False


def _install_arch_package(downloaded_file, _temp_dir):
    """Arch packages are not handled; say how to install by hand."""
    print("Arch package format not yet supported in this script")
    print("Please install manually with: sudo pacman -U " + downloaded_file)
    return False


# Handle different file types, by suffix, in the order they are tried.
_DOWNLOAD_INSTALLERS = [
    (".deb", lambda downloaded_file, _temp_dir: install_deb_package(downloaded_file)),
    (".pkg.tar.zst", _install_arch_package),
    (".zip", _install_from_zip),
    (".tar.gz", _install_from_tarball),
]


def _install_downloaded(downloaded_file, temp_dir):
    """Install from whatever kind of file was downloaded."""
    for suffix, installer in _DOWNLOAD_INSTALLERS:
        if downloaded_file.endswith(suffix):
            return installer(downloaded_file, temp_dir)
    print(f"Unsupported file format: {downloaded_file}")
    return False


def install_from_binary():
    """Download and install OpenBAO from precompiled binary."""
    try:
        platform_str = detect_platform()
        print(f"Detected platform: {platform_str}")

        # NetBSD has no verified prebuilt; OpenBSD DOES (Phase 13.1.I -- the
        # official v2.5.4 binary is verified to run on OpenBSD 7.9), so only
        # NetBSD falls through to the source build here.
        if platform_str.startswith("netbsd"):
            print(
                "NetBSD precompiled binaries are not available from OpenBAO releases."
            )
            print("Please install manually or use the package manager option.")
            return False

        # Always the pinned version: its archives' SHA-256 are pinned in
        # installer/openbao/bao-sha256.txt and checked after download, and on
        # OpenBSD it is also the release verified to run (pinsyscalls/W^X).
        # A newer release means bumping _PINNED_VERSION and that file.
        version = _PINNED_VERSION
        print(f"Using pinned version {version}")

        # OpenBAO download URL pattern - try different naming conventions
        base_url = f"https://github.com/openbao/openbao/releases/download/{version}"

        # Build filename candidates matching OpenBAO's actual release naming.
        possible_filenames = _candidate_filenames(platform_str, version.lstrip("v"))

        # Create temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            # Try each filename pattern
            downloaded_file = _download_first_available(
                base_url, possible_filenames, temp_dir
            )

            if not downloaded_file:
                print("All download attempts failed.")
                print("You may need to download OpenBAO manually from:")
                print("https://github.com/openbao/openbao/releases")
                return False

            return _install_downloaded(downloaded_file, temp_dir)

    except Exception as e:
        print(f"Binary installation failed: {e}")
        return False


def install_deb_package(deb_file):
    """Install OpenBAO from .deb package."""
    try:
        print("Installing OpenBAO .deb package...")
        result = subprocess.run(
            ["sudo", "dpkg", "-i", deb_file],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            print("OpenBAO installed successfully via dpkg!")
            return True
        else:
            print(f"dpkg installation failed: {result.stderr}")
            # If sudo failed, try extracting manually
            if "sudo:" in result.stderr or "password" in result.stderr.lower():
                print(
                    "Cannot use sudo in this environment. Trying manual extraction..."
                )
                return extract_from_deb(deb_file)

            # Try to fix dependencies
            print("Attempting to fix dependencies...")
            subprocess.run(
                ["sudo", "apt-get", "install", "-f"], capture_output=True, check=False
            )
            return check_openbao_installed()
    except FileNotFoundError:
        print("dpkg not found - not a Debian/Ubuntu system")
        return False
    except Exception as e:
        print(f"Error installing .deb package: {e}")
        return extract_from_deb(deb_file)


def extract_from_deb(deb_file):
    """Extract binary from .deb package manually."""
    try:
        import tempfile

        print("Extracting binary from .deb package...")

        with tempfile.TemporaryDirectory() as temp_dir:
            # Extract .deb file (which is an ar archive)
            result = subprocess.run(
                ["ar", "x", deb_file],
                cwd=temp_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                print("ar command not available, trying alternative method...")
                return False

            # Find and extract data.tar.* file
            data_files = [f for f in os.listdir(temp_dir) if f.startswith("data.tar")]
            if not data_files:
                print("No data.tar file found in .deb package")
                return False

            data_file = os.path.join(temp_dir, data_files[0])
            extract_dir = os.path.join(temp_dir, "extracted")
            os.makedirs(extract_dir)

            # Extract the data archive
            if data_file.endswith(".xz"):
                subprocess.run(["tar", "xf", data_file, "-C", extract_dir], check=False)
            elif data_file.endswith(".gz"):
                subprocess.run(
                    ["tar", "xzf", data_file, "-C", extract_dir], check=False
                )
            else:
                subprocess.run(["tar", "xf", data_file, "-C", extract_dir], check=False)

            # Find the bao binary
            for root, _dirs, files in os.walk(extract_dir):
                if "bao" in files:
                    binary_path = os.path.join(root, "bao")

                    # Make executable
                    # nosemgrep: insecure-file-permissions -- owner-only executable mode for the downloaded binary
                    os.chmod(
                        binary_path, 0o700
                    )  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions

                    # Install to user's local bin
                    install_path = os.path.expanduser("~/.local/bin")
                    os.makedirs(install_path, exist_ok=True)
                    target_path = os.path.join(install_path, "bao")

                    shutil.copy2(binary_path, target_path)
                    print(f"OpenBAO extracted and installed to: {target_path}")
                    print("You may need to add ~/.local/bin to your PATH")
                    return True

            print("bao binary not found in .deb package")
            return False

    except Exception as e:
        print(f"Error extracting from .deb package: {e}")
        return False


def _writable_or_created(path):
    """True when ``path`` exists writable, or could be created writable."""
    if os.path.exists(path):
        return os.access(path, os.W_OK)
    try:
        os.makedirs(path, exist_ok=True)
        return os.access(path, os.W_OK)
    except Exception:  # noqa: BLE001
        return False


def _first_creatable(paths):
    """The first of ``paths`` that exists or can be created, or None."""
    for path in paths:
        try:
            os.makedirs(path, exist_ok=True)
            return path
        except Exception:  # noqa: BLE001
            continue
    return None


def get_install_path():
    """Get appropriate installation path for the binary."""
    system = platform.system().lower()

    if system == "windows":
        # Try common Windows paths with proper Windows path separators
        paths = [
            os.path.normpath(os.path.expanduser("~/AppData/Local/bin")),
            os.path.normpath("C:/Program Files/OpenBAO"),
            os.path.normpath(os.path.expanduser("~/bin")),
        ]
    else:
        # Unix-like systems
        paths = [
            "/usr/local/bin",
            os.path.expanduser("~/.local/bin"),
            "/opt/openbao/bin",
        ]

    # Check if any of these paths exist and are writable
    for path in paths:
        if _writable_or_created(path):
            return path

    # Fallback to first path that we can create
    return _first_creatable(paths)


def _install_on_openbsd():
    """OpenBSD: the verified prebuilt first, then the source build."""
    # Phase 13.1.I: the official prebuilt v2.5.4 is verified to run on
    # OpenBSD (scripts/verify-openbao-openbsd.sh), so prefer it -- no Go
    # toolchain, works air-gapped -- and fall back to the source build only
    # if the download/extract fails.
    print("OpenBSD detected - trying the prebuilt OpenBAO binary first...")
    if install_from_binary():
        if check_openbao_installed():
            print("\nOpenBAO installation completed successfully!")
            return 0
        install_path = get_install_path()
        if install_path and check_openbao_at_path(install_path):
            print("\nOpenBAO installation completed successfully!")
            print(f"Note: OpenBAO installed to {install_path} but not in current PATH")
            return 0
    print("\nPrebuilt unavailable - falling back to source build...")
    if install_via_package_manager() and check_openbao_installed():
        print("\nOpenBAO installation completed successfully!")
        return 0
    print("\nContinuing with development setup (OpenBAO optional)...")
    return 0


def _install_on_netbsd():
    """NetBSD: no verified prebuilt, so the package-manager/source path."""
    print("NetBSD detected - trying package installation...")
    # No verified prebuilt for NetBSD -- source build via the package-manager
    # path (which offers the build-from-source option).
    if install_via_package_manager() and check_openbao_installed():
        print("\nOpenBAO installation completed successfully!")
        return 0
    print("\nContinuing with development setup (OpenBAO optional)...")
    return 0  # Exit gracefully instead of failing


def _report_binary_install():
    """After a binary install: find the bao it installed; the exit status."""
    # First check if it's accessible via PATH
    if check_openbao_installed():
        print("\nOpenBAO installation completed successfully!")
        return 0

    # If not in PATH, check if it was installed to the expected location
    install_path = get_install_path()
    if install_path and check_openbao_at_path(install_path):
        print("\nOpenBAO installation completed successfully!")
        print(f"Note: OpenBAO installed to {install_path} but not in current PATH")
        print(
            f"Add {install_path} to your PATH or use the full path: {os.path.join(install_path, 'bao')}"
        )
        return 0
    print("Installation completed but 'bao' command not found in PATH")
    print("You may need to add the installation directory to your PATH")
    return 1


def main():
    """Main installation function."""
    print("OpenBAO Installation Script")
    print("=" * 40)

    # Check if already installed
    if check_openbao_installed():
        return 0

    # Special handling for BSD systems
    system = platform.system().lower()
    if system == "openbsd":
        return _install_on_openbsd()

    if system == "netbsd":
        return _install_on_netbsd()

    # For other platforms, try package manager first
    if install_via_package_manager():
        # Verify installation
        if check_openbao_installed():
            return 0

    # Fall back to binary installation
    print("\nFalling back to binary installation...")
    if install_from_binary():
        return _report_binary_install()
    print("\nAutomatic installation failed.")
    print("Please install OpenBAO manually:")
    print("1. Visit: https://github.com/openbao/openbao/releases")
    print("2. Download the appropriate binary for your platform")
    print("3. Extract and place 'bao' binary in your PATH")
    return 1


if __name__ == "__main__":
    sys.exit(main())
