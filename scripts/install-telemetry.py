#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
OpenTelemetry and Prometheus installation script for SysManage development environment.
Automatically detects platform and installs components accordingly.
"""

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import requests
from telemetry_otel_build import build_otel_collector_from_source


def safe_extract_tar(tar, path):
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

    # Use filter='data' to suppress Python 3.14 deprecation warning
    # This is safe because we're already filtering members manually
    try:
        tar.extractall(path, members=safe_members(tar), filter="data")
    except TypeError:
        # Older Python versions don't support filter parameter
        tar.extractall(path, members=safe_members(tar))


def safe_extract_zip(zip_file, path):
    """Safely extract zip file, preventing path traversal attacks.

    CodeQL's ``py/tarslip`` covers zip-slip.  We don't call
    ``zip_file.extract`` directly with the (potentially crafted)
    member name -- instead we read the bytes via ``zip_file.read`` and
    write them under a path we construct ourselves after explicit
    sanitization:

      * absolute-path members rejected (``os.path.isabs``)
      * any ``..`` segment rejected
      * resolved target must stay inside ``path``

    This matches the pattern CodeQL's data-flow analysis recognizes as
    a sanitizer sink.
    """
    abs_path = os.path.abspath(path)
    for member in zip_file.namelist():
        if os.path.isabs(member) or ".." in member.replace("\\", "/").split("/"):
            raise ValueError(f"Unsafe zip member rejected: {member!r}")
        target = os.path.abspath(os.path.join(abs_path, member))
        if target != abs_path and not target.startswith(abs_path + os.sep):
            raise ValueError(f"Unsafe zip member rejected: {member!r}")

        if member.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with zip_file.open(member) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def detect_platform():
    """Detect the current platform and return appropriate binary info."""
    system = platform.system().lower()
    machine = platform.machine().lower()

    # Map Python's machine names to standard naming convention
    if machine in ["x86_64", "amd64"]:
        arch = "amd64"
    elif machine in ["aarch64", "arm64"]:
        arch = "arm64"
    elif machine in ["armv7l", "armv6l"]:
        arch = "arm"
    else:
        arch = machine

    if system == "linux":
        platform_name = "linux"
    elif system == "darwin":
        platform_name = "darwin"
    elif system == "windows":
        platform_name = "windows"
    elif system == "freebsd":
        platform_name = "freebsd"
    elif system == "netbsd":
        platform_name = "netbsd"
    elif system == "openbsd":
        platform_name = "openbsd"
    else:
        platform_name = system

    return platform_name, arch


def check_system_requirements():
    """Check if the system has required dependencies."""
    print("🔍 Checking system requirements...")

    # Check if we're on a supported system
    system = platform.system().lower()
    if system not in ["linux", "darwin", "windows", "netbsd", "openbsd", "freebsd"]:
        print(f"❌ Unsupported operating system: {system}")
        return False

    # Check if we have required tools
    required_tools = ["curl", "tar"]
    if system == "windows":
        required_tools = ["curl", "tar"]  # Windows 10+ has these built-in

    for tool in required_tools:
        if not shutil.which(tool):
            print(f"❌ Required tool not found: {tool}")
            return False

    print("✅ System requirements met")
    return True


def stop_service(service_name):
    """Stop a systemd service if it's running."""
    try:
        # Check if service exists and is running
        result = subprocess.run(
            ["systemctl", "is-active", service_name],
            capture_output=True,
            text=True,
            check=False,
        )

        if result.stdout.strip() == "active":
            print(f"⏸️  Stopping {service_name} service...")
            subprocess.run(["systemctl", "stop", service_name], check=True)
            return True
        return False
    except Exception as e:
        print(f"⚠️  Could not stop {service_name}: {e}")
        return False


def start_service(service_name):
    """Start a systemd service."""
    try:
        print(f"▶️  Starting {service_name} service...")
        subprocess.run(["systemctl", "start", service_name], check=True)
        return True
    except Exception as e:
        print(f"⚠️  Could not start {service_name}: {e}")
        return False


def _download_file(url, dest_path):
    """Stream ``url`` to ``dest_path``."""
    response = requests.get(url, stream=True, timeout=300)
    response.raise_for_status()

    with open(dest_path, "wb") as f:
        for chunk in response.iter_content(chunk_size=8192):
            f.write(chunk)


def _prometheus_already_installed():
    """True (and say where) when Prometheus is already installed."""
    # Check if Prometheus is already installed
    # First check system PATH
    if shutil.which("prometheus"):
        print("✅ Prometheus is already installed (system PATH)")
        return True

    # For BSD systems, also check ~/.local/bin where we build from source
    home_prometheus = Path.home() / ".local" / "bin" / "prometheus"
    if home_prometheus.exists():
        print("✅ Prometheus is already installed (~/.local/bin)")
        return True

    # On Windows, also check if binary exists in install directory (might be running)
    platform_name, _ = detect_platform()
    if platform_name == "windows":
        install_dir = os.path.expanduser(r"~\AppData\Local\bin")
        prometheus_binary = os.path.join(install_dir, "prometheus.exe")
        if os.path.exists(prometheus_binary):
            print("✅ Prometheus is already installed (found in local bin)")
            print(f"💡 Add {install_dir} to your PATH if not already present")
            return True
    return False


def _extract_prometheus(platform_name, archive_path, extract_dir):
    """Unpack the release archive; the directory it unpacked to."""
    os.makedirs(extract_dir, exist_ok=True)

    if platform_name == "windows":
        with zipfile.ZipFile(archive_path, "r") as zip_file:
            safe_extract_zip(zip_file, extract_dir)
    else:
        with tarfile.open(archive_path, "r:gz") as tar:
            safe_extract_tar(tar, extract_dir)

    # Find the extracted directory
    extracted_contents = os.listdir(extract_dir)
    if not extracted_contents:
        raise Exception("No files found in extracted archive")

    return os.path.join(extract_dir, extracted_contents[0])


def _prometheus_install_dir(platform_name):
    """Install to appropriate location based on platform."""
    if platform_name == "windows":
        # Use user-writable directory on Windows
        install_dir = os.path.expanduser(r"~\AppData\Local\bin")
        os.makedirs(install_dir, exist_ok=True)
        return install_dir
    if platform_name == "freebsd":
        # BSD systems use /usr/pkg/bin or /usr/local/bin
        # Check which exists, prefer /usr/pkg/bin on NetBSD
        if os.path.exists("/usr/pkg/bin"):
            return "/usr/pkg/bin"
        return "/usr/local/bin"
    return "/usr/local/bin"


def _copy_prometheus_binaries(platform_name, prometheus_dir, install_dir):
    """Copy prometheus and promtool into ``install_dir``; False if not allowed."""
    prometheus_binary = "prometheus.exe" if platform_name == "windows" else "prometheus"
    promtool_binary = "promtool.exe" if platform_name == "windows" else "promtool"

    # Copy binaries (may require sudo on Unix)
    try:
        shutil.copy2(
            os.path.join(prometheus_dir, prometheus_binary),
            os.path.join(install_dir, prometheus_binary),
        )
        shutil.copy2(
            os.path.join(prometheus_dir, promtool_binary),
            os.path.join(install_dir, promtool_binary),
        )
    except PermissionError:
        # Try with sudo/doas
        print(f"⚠️  Need elevated privileges to install to {install_dir}")
        print("   Telemetry binaries downloaded but not installed")
        print(f"   You can manually copy them from: {prometheus_dir}")
        return False

    # Make executable on Unix-like systems.  0o755 is the
    # standard /usr/local/bin convention for shipped binaries
    # (owner rwx, group/other rx).  CodeQL's
    # ``py/overly-permissive-file`` flags world-readable bits
    # regardless of file type -- false positive on executables
    # that have no business being mode 0o700.  Each chmod below
    # carries a ``codeql[...]`` comment saying so, which the
    # alert-suppression query in .github/codeql/codeql-config.yml
    # reads.
    if platform_name != "windows":
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a program file, executable by design; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod(os.path.join(install_dir, prometheus_binary), 0o755)
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a program file, executable by design; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod(os.path.join(install_dir, promtool_binary), 0o755)
    else:
        # Provide PATH hint for Windows users
        print(f"💡 Add {install_dir} to your PATH to use 'prometheus' command globally")
    return True


def _download_and_install_prometheus():
    """Download the Prometheus release and install it; True on success."""
    platform_name, arch = detect_platform()
    version = "2.48.0"  # Latest stable version

    if platform_name == "windows":
        filename = f"prometheus-{version}.windows-{arch}.zip"
    else:
        filename = f"prometheus-{version}.{platform_name}-{arch}.tar.gz"
    url = f"https://github.com/prometheus/prometheus/releases/download/v{version}/{filename}"

    print(f"Downloading Prometheus {version} for {platform_name}-{arch}...")

    with tempfile.TemporaryDirectory() as temp_dir:
        archive_path = os.path.join(temp_dir, filename)

        # Download
        _download_file(url, archive_path)

        # Extract
        prometheus_dir = _extract_prometheus(
            platform_name, archive_path, os.path.join(temp_dir, "extracted")
        )

        install_dir = _prometheus_install_dir(platform_name)

        # Stop prometheus service if running (to avoid "Text file busy" error)
        prometheus_was_running = False
        if platform_name == "linux" and os.path.exists("/etc/systemd/system"):
            prometheus_was_running = stop_service("prometheus")

        if not _copy_prometheus_binaries(platform_name, prometheus_dir, install_dir):
            return False

        # Restart prometheus service if it was running
        if prometheus_was_running:
            start_service("prometheus")

    print("✅ Prometheus installed successfully")
    return True


def install_prometheus():
    """Install Prometheus if not already installed."""
    print("\n🔧 Installing Prometheus...")

    if _prometheus_already_installed():
        return True

    try:
        return _download_and_install_prometheus()
    except Exception as e:
        print(f"❌ Failed to install Prometheus: {e}")
        return False


# How each BSD installs a package, and what to tell the user to run by hand.
# Anything else defaults to pkgin (NetBSD).
_GNU_PACKAGE_INSTALL = {
    "netbsd": ["sudo", "pkgin", "-y", "install"],  # NetBSD uses pkgin
    "openbsd": ["doas", "pkg_add"],  # OpenBSD uses pkg_add and doas
    "freebsd": ["sudo", "pkg", "install", "-y"],  # FreeBSD uses pkg and sudo
}
_GNU_PACKAGE_HINT = {
    "openbsd": "doas pkg_add",
    "freebsd": "sudo pkg install",
}


def _missing_gnu_packages():
    """The packages that provide the absent GNU tools."""
    # Check if required GNU tools are available
    has_gfind = shutil.which("gfind") is not None
    has_gxargs = shutil.which("gxargs") is not None
    has_gdirname = shutil.which("gdirname") is not None

    missing = []
    if not has_gfind or not has_gxargs:
        missing.append("findutils")
    if not has_gdirname:
        missing.append("coreutils")
    return missing


def _install_gnu_package(system, package):
    """Install one package with the platform's package manager; True on success."""
    command = _GNU_PACKAGE_INSTALL.get(system, ["sudo", "pkgin", "-y", "install"])
    result = subprocess.run(
        command + [package],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    if result.returncode == 0:
        print(f"   ✓ {package} installed successfully")
        return True
    print(f"   ❌ Failed to install {package}: {result.stderr}")
    hint = _GNU_PACKAGE_HINT.get(system, "sudo pkgin install")
    print(f"   Please install manually: {hint} {package}")
    return False


def check_gnu_tools():
    """Check for GNU tools (gfind, gxargs, gdirname) on BSD systems."""
    system = platform.system().lower()
    if system not in ["netbsd", "openbsd", "freebsd"]:
        return True  # Not needed on non-BSD systems

    print("🔍 Checking for GNU tools (required for build)...")

    missing = _missing_gnu_packages()
    if not missing:
        print("   ✓ GNU tools already installed")
        return True

    print(f"   ⚠️  Missing packages: {', '.join(missing)}")

    # On OpenBSD, just give instructions rather than trying to auto-install
    if system == "openbsd":
        print("   Please install the missing packages manually:")
        print(f"   doas pkg_add {' '.join(missing)}")
        print("   Then re-run the installation.")
        return False

    print("   Installing required packages...")

    # Try to install using appropriate package manager for the platform
    try:
        return all(_install_gnu_package(system, package) for package in missing)
    except Exception as e:
        print(f"   ❌ Failed to install packages: {e}")
        if platform.system().lower() == "openbsd":
            print(f"   Please install manually: doas pkg_add {' '.join(missing)}")
        else:
            print(f"   Please install manually: sudo pkgin install {' '.join(missing)}")
        return False


_OTEL_RELEASES = "https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download"


def _otel_linux_deb(version, platform_name, arch):
    """Ubuntu/Debian: install the .deb and enable its service."""
    filename = f"otelcol-contrib_{version}_linux_{arch}.deb"
    url = f"{_OTEL_RELEASES}/v{version}/{filename}"

    print(
        f"Downloading OpenTelemetry Collector {version} for {platform_name}-{arch}..."
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        deb_path = os.path.join(temp_dir, filename)

        # Download
        _download_file(url, deb_path)

        # Install using dpkg
        subprocess.run(["sudo", "dpkg", "-i", deb_path], check=True)

        # Enable and start the service
        subprocess.run(["sudo", "systemctl", "enable", "otelcol-contrib"], check=True)
        print("📝 OpenTelemetry Collector service enabled")


def _otel_linux_tarball(version, platform_name, arch):
    """Generic Linux - download binary into /usr/local/bin."""
    filename = f"otelcol-contrib_{version}_{platform_name}_{arch}.tar.gz"
    url = f"{_OTEL_RELEASES}/v{version}/{filename}"

    print(
        f"Downloading OpenTelemetry Collector {version} for {platform_name}-{arch}..."
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        archive_path = os.path.join(temp_dir, filename)

        # Download
        _download_file(url, archive_path)

        # Extract
        with tarfile.open(archive_path, "r:gz") as tar:
            safe_extract_tar(tar, temp_dir)

        # Stop otelcol-contrib service if running (to avoid "Text file busy" error)
        otelcol_was_running = False
        if os.path.exists("/etc/systemd/system"):
            otelcol_was_running = stop_service("otelcol-contrib")

        # Install to /usr/local/bin
        shutil.copy2(
            os.path.join(temp_dir, "otelcol-contrib"), "/usr/local/bin/otelcol-contrib"
        )
        # 0o755 is required for an executable in /usr/local/bin;
        # see prometheus chmod block for CodeQL FP rationale.
        # nosemgrep: insecure-file-permissions -- an executable in /usr/local/bin needs 0755; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod("/usr/local/bin/otelcol-contrib", 0o755)

        # Restart service if it was running
        if otelcol_was_running:
            start_service("otelcol-contrib")


def _otel_linux(version, platform_name, arch):
    """Linux: the .deb on Debian/Ubuntu, otherwise the tarball."""
    # Use .deb package for Ubuntu/Debian
    if os.path.exists("/etc/debian_version"):
        _otel_linux_deb(version, platform_name, arch)
    else:
        _otel_linux_tarball(version, platform_name, arch)


def _download_otel_unix_binary(version, platform_name, arch):
    """Download and install the prebuilt binary; False if it cannot be installed.

    A missing release (HTTP 404) raises requests.exceptions.HTTPError.
    """
    filename = f"otelcol-contrib_{version}_{platform_name}_{arch}.tar.gz"
    url = f"{_OTEL_RELEASES}/v{version}/{filename}"

    print(
        f"Attempting to download OpenTelemetry Collector {version} for {platform_name}-{arch}..."
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        archive_path = os.path.join(temp_dir, filename)

        # Try downloading binary
        _download_file(url, archive_path)

        # Extract
        with tarfile.open(archive_path, "r:gz") as tar:
            safe_extract_tar(tar, temp_dir)

        # Determine install directory (BSD uses /usr/pkg/bin or /usr/local/bin)
        if platform_name == "freebsd" and os.path.exists("/usr/pkg/bin"):
            install_dir = "/usr/pkg/bin"
        else:
            install_dir = "/usr/local/bin"

        # Install binary
        try:
            shutil.copy2(
                os.path.join(temp_dir, "otelcol-contrib"),
                os.path.join(install_dir, "otelcol-contrib"),
            )
            # 0o755 -- see prometheus chmod block for rationale.
            # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- a program file, executable by design; codeql[py/overly-permissive-file] an installed program, executable by design
            os.chmod(os.path.join(install_dir, "otelcol-contrib"), 0o755)
        except PermissionError:
            print(f"⚠️  Need elevated privileges to install to {install_dir}")
            print("   OTEL Collector binary downloaded but not installed")
            print(f"   You can manually copy it from: {temp_dir}")
            return False
    return None


def _otel_unix_binary_or_source(version, platform_name, arch):
    """macOS and BSD systems - try binary first, build from source as fallback."""
    try:
        return _download_otel_unix_binary(version, platform_name, arch)
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 404:
            # Binary not available, try building from source
            print("⚠️  Pre-built binary not available, building from source...")
            return build_otel_collector_from_source(version, platform_name, arch)
        raise


def _otel_windows(version, platform_name, arch):
    """Windows - use tar.gz format like other platforms."""
    filename = f"otelcol-contrib_{version}_{platform_name}_{arch}.tar.gz"
    url = f"{_OTEL_RELEASES}/v{version}/{filename}"

    print(
        f"Downloading OpenTelemetry Collector {version} for {platform_name}-{arch}..."
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        archive_path = os.path.join(temp_dir, filename)

        # Download
        _download_file(url, archive_path)

        # Extract tar.gz
        with tarfile.open(archive_path, "r:gz") as tar:
            safe_extract_tar(tar, temp_dir)

        # Install to user's local bin directory
        install_dir = os.path.expanduser(r"~\AppData\Local\bin")
        os.makedirs(install_dir, exist_ok=True)

        shutil.copy2(
            os.path.join(temp_dir, "otelcol-contrib.exe"),
            os.path.join(install_dir, "otelcol-contrib.exe"),
        )

        # Provide PATH hint for Windows users
        print(
            f"💡 Add {install_dir} to your PATH to use 'otelcol-contrib' command globally"
        )


# platform -> installer.  An installer returns None when it installed the
# collector (the caller then reports success) or a bool to return as is.
_OTEL_INSTALLERS = {
    "linux": _otel_linux,
    "darwin": _otel_unix_binary_or_source,
    "freebsd": _otel_unix_binary_or_source,
    "netbsd": _otel_unix_binary_or_source,
    "openbsd": _otel_unix_binary_or_source,
    "windows": _otel_windows,
}


def install_otel_collector():
    """Install OpenTelemetry Collector if not already installed."""
    print("\n🔧 Installing OpenTelemetry Collector...")

    # Check if OTEL Collector is already installed
    if shutil.which("otelcol-contrib"):
        print("✅ OpenTelemetry Collector is already installed")
        return True

    try:
        platform_name, arch = detect_platform()
        version = "0.136.0"  # Latest stable version

        installer = _OTEL_INSTALLERS.get(platform_name)
        if installer is None:
            print(f"❌ Unsupported platform for OTEL Collector: {platform_name}")
            return False

        outcome = installer(version, platform_name, arch)
        if outcome is not None:
            return outcome

        print("✅ OpenTelemetry Collector installed successfully")
        return True

    except Exception as e:
        print(f"❌ Failed to install OpenTelemetry Collector: {e}")
        return False


def _config_dirs(system):
    """The configuration directories to create on ``system``."""
    if system == "windows":
        # Windows-specific directories
        return [
            os.path.expanduser(r"~\AppData\Local\otelcol-contrib"),
            os.path.expanduser(r"~\AppData\Local\prometheus"),
            os.path.expanduser(r"~\AppData\Local\prometheus\data"),
            os.path.expanduser(r"~\AppData\Local\prometheus\logs"),
        ]
    # Unix-like systems
    return [
        "/etc/otelcol-contrib",
        "/etc/prometheus",
        "/var/lib/prometheus",
        "/var/log/prometheus",
    ]


def _create_config_dir(system, config_dir):
    """Create one configuration directory (via sudo if need be); True on success."""
    try:
        if system == "windows":
            os.makedirs(config_dir, exist_ok=True)
        else:
            os.makedirs(config_dir, exist_ok=True, mode=0o755)
        print(f"✅ Created directory: {config_dir}")
        return True
    except PermissionError:
        if system == "windows":
            print(f"❌ Failed to create directory {config_dir}: Permission denied")
            return False
    try:
        subprocess.run(["sudo", "mkdir", "-p", config_dir], check=True)
        subprocess.run(["sudo", "chmod", "755", config_dir], check=True)
        print(f"✅ Created directory (with sudo): {config_dir}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Failed to create directory {config_dir}: {e}")
        return False


def create_config_directories():
    """Create necessary configuration directories."""
    print("\n📁 Creating configuration directories...")

    system = platform.system().lower()
    return all(
        _create_config_dir(system, config_dir) for config_dir in _config_dirs(system)
    )


def _find_pip():
    """The pip to use: the project's .venv one, else pip/pip3 on PATH."""
    # Find pip in virtual environment
    venv_path = Path(__file__).parent.parent / ".venv"
    if not venv_path.exists():
        return shutil.which("pip") or shutil.which("pip3")
    if platform.system() == "Windows":
        return venv_path / "Scripts" / "pip.exe"
    return venv_path / "bin" / "pip"


def _chown_tree(top, uid, gid):
    """Give everything under ``top`` to uid:gid, skipping what fails."""
    for root, dirs, files in os.walk(top):
        try:
            os.chown(root, uid, gid)
            for d in dirs:
                os.chown(os.path.join(root, d), uid, gid)
            for f in files:
                os.chown(os.path.join(root, f), uid, gid)
        except Exception:  # noqa: BLE001
            # Best-effort ownership fix; ignore failures
            # on individual cache entries (e.g. broken
            # symlinks, race with concurrent pip runs).
            _ = None


def _fix_pip_cache_ownership(original_user):
    """Hand the invoking user's pip cache back to them (best effort)."""
    try:
        import pwd

        user_info = pwd.getpwnam(original_user)
        user_home = user_info.pw_dir
        uid = user_info.pw_uid
        gid = user_info.pw_gid

        # Fix pip cache directory ownership before running pip
        if platform.system() == "Darwin":
            pip_cache_dir = os.path.join(user_home, "Library", "Caches", "pip")
        else:
            pip_cache_dir = os.path.join(user_home, ".cache", "pip")

        if os.path.exists(pip_cache_dir):
            print("  Fixing pip cache permissions...")
            _chown_tree(pip_cache_dir, uid, gid)
    except Exception:  # noqa: BLE001
        # Best-effort permission fix -- don't block install.
        _ = None


def install_python_packages():
    """Install required Python packages for OpenTelemetry."""
    print("\n🐍 Installing Python OpenTelemetry packages...")

    packages = [
        "opentelemetry-api>=1.25.0,<2.0.0",
        "opentelemetry-sdk>=1.25.0,<2.0.0",
        "opentelemetry-instrumentation>=0.46b0,<1.0.0",
        "opentelemetry-exporter-otlp>=1.25.0,<2.0.0",
        "opentelemetry-instrumentation-fastapi>=0.46b0,<1.0.0",
        "opentelemetry-instrumentation-sqlalchemy>=0.46b0,<1.0.0",
        "opentelemetry-instrumentation-requests>=0.46b0,<1.0.0",
        "opentelemetry-instrumentation-logging>=0.46b0,<1.0.0",
        "opentelemetry-exporter-prometheus>=0.46b0,<1.0.0",
    ]

    try:
        pip_path = _find_pip()

        if not pip_path or not os.path.exists(pip_path):
            print("❌ pip not found. Please ensure virtual environment is set up.")
            return False

        # Install packages
        cmd = [str(pip_path), "install"] + packages

        # Fix pip cache permissions if running with elevated privileges (Linux/macOS only)
        if platform.system() in ["Linux", "Darwin"] and os.geteuid() == 0:
            # Get the original user
            original_user = (
                os.environ.get("SUDO_USER")
                or os.environ.get("DOAS_USER")
                or os.environ.get("ORIGINAL_USER")
            )
            if original_user:
                _fix_pip_cache_ownership(original_user)

        subprocess.run(cmd, check=True)

        print("✅ Python OpenTelemetry packages installed successfully")
        return True

    except subprocess.CalledProcessError as e:
        print(f"❌ Failed to install Python packages: {e}")
        return False


def _needs_elevation():
    """True when a system install directory is not writable by this user."""
    # Check if we can write to common installation directories
    test_dirs = ["/usr/local/bin", "/etc"]
    return any(
        os.path.exists(test_dir) and not os.access(test_dir, os.W_OK)
        for test_dir in test_dirs
    )


def main():
    """Main installation function."""
    print("🚀 SysManage Telemetry Stack Installation")
    print("=========================================")
    print("This will install:")
    print("  • OpenTelemetry Collector")
    print("  • Prometheus")
    print("  • Python OpenTelemetry packages")
    print()

    # Check system requirements
    if not check_system_requirements():
        sys.exit(1)

    # Check for elevated privileges only if needed
    if platform.system() != "Windows" and _needs_elevation() and os.geteuid() != 0:
        print(
            "❌ This script requires elevated privileges to install to system directories."
        )
        print("Please run: sudo python3 scripts/install-telemetry.py")
        print("Or ensure /usr/local/bin and /etc are writable by your user.")
        sys.exit(1)

    total_steps = 4

    # Install components
    steps = [
        create_config_directories,
        install_prometheus,
        install_otel_collector,
        install_python_packages,
    ]
    success_count = sum(1 for step in steps if step())

    # Final success check
    if success_count == total_steps:
        print("\n🎉 Telemetry stack installation completed successfully!")
        print("\nNext steps:")
        print(
            "  1. Configure OpenTelemetry Collector (/etc/otelcol-contrib/config.yaml)"
        )
        print("  2. Configure Prometheus (/etc/prometheus/prometheus.yml)")
        print("  3. Start services with: make start-telemetry")
        print("  4. Enable Grafana integration in SysManage settings")
    else:
        print(
            f"\n⚠️  Installation partially completed ({success_count}/{total_steps} steps)"
        )
        print("Please check error messages above and retry failed components.")
        sys.exit(1)


if __name__ == "__main__":
    main()
