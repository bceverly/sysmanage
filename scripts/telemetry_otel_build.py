# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Build the OpenTelemetry Collector from source, for the BSDs.

Upstream publishes no prebuilt collector for NetBSD or OpenBSD (and not
always for FreeBSD), so scripts/install-telemetry.py falls back to this
when the release download 404s.  It lives in its own module only to keep
install-telemetry.py readable; install-telemetry.py imports it from the
directory it runs from.
"""

import os
import shutil
import subprocess
import tempfile

BSD_PLATFORMS = ["netbsd", "openbsd", "freebsd"]

# Replace bash with /bin/sh: wanted on every BSD.
_SH_SED_COMMANDS = [
    ["sed", "-i", "s|/bin/bash|/bin/sh|g", "Makefile"],
    ["sed", "-i", "s|/bin/bash|/bin/sh|g", "Makefile.Common"],
    ["sed", "-i", "s|bash -c|/bin/sh -c|g", "Makefile"],
    ["sed", "-i", "s|bash -c|/bin/sh -c|g", "Makefile.Common"],
]

# Use sed to replace GNU tools and bash references in all relevant files
_OPENBSD_SED_COMMANDS = [
    # Fix the TO_MOD_DIR variable (missing -exec)
    [
        "sed",
        "-i",
        "s|TO_MOD_DIR=dirname {} \\\\;|TO_MOD_DIR=-exec dirname {} \\\\;|g",
        "Makefile",
    ],
    # Replace find with gfind - be more comprehensive
    ["sed", "-i", "s|$(shell find |$(shell gfind |g", "Makefile"],
    ["sed", "-i", "s|$(shell find |$(shell gfind |g", "Makefile.Common"],
    ["sed", "-i", "s|\\bfind |gfind |g", "Makefile"],
    ["sed", "-i", "s|\\bfind |gfind |g", "Makefile.Common"],
    ["sed", "-i", "s|{ find |{ gfind |g", "Makefile"],
    ["sed", "-i", "s|{ find |{ gfind |g", "Makefile.Common"],
    # Replace xargs with gxargs - be more comprehensive
    ["sed", "-i", "s|\\bxargs |gxargs |g", "Makefile"],
    ["sed", "-i", "s|\\bxargs |gxargs |g", "Makefile.Common"],
    ["sed", "-i", "s| xargs | gxargs |g", "Makefile"],
    ["sed", "-i", "s| xargs | gxargs |g", "Makefile.Common"],
    # Replace bash with /bin/sh in all files
    *_SH_SED_COMMANDS,
]

# The same three rewrites applied to every .mk file on OpenBSD.
_OPENBSD_MK_SED_EXPRESSIONS = [
    "s|/bin/bash|/bin/sh|g",
    "s|\\bfind |gfind |g",
    "s|\\bxargs\\b|gxargs|g",
]

# Remove DataDog components and filestats receiver
_INCOMPATIBLE_IMPORTS = [
    'datadogconnector "github.com/open-telemetry/opentelemetry-collector-contrib/connector/datadogconnector"',
    'datadogexporter "github.com/open-telemetry/opentelemetry-collector-contrib/exporter/datadogexporter"',
    'datadogprocessor "github.com/open-telemetry/opentelemetry-collector-contrib/processor/datadogprocessor"',
    'datadogreceiver "github.com/open-telemetry/opentelemetry-collector-contrib/receiver/datadogreceiver"',
    'filestatsreceiver "github.com/open-telemetry/opentelemetry-collector-contrib/receiver/filestatsreceiver"',
]

# Remove factory registrations
_INCOMPATIBLE_FACTORIES = [
    "datadogconnector.NewFactory(),",
    "datadogexporter.NewFactory(),",
    "datadogprocessor.NewFactory(),",
    "datadogreceiver.NewFactory(),",
    "filestatsreceiver.NewFactory(),",
]

# Try different possible locations for the collector and builder
_COLLECTOR_PATHS = [
    "./cmd/otelcol-contrib",
    "./cmd/otelcontribcol",
    "./cmd/opentelemetry-collector-contrib",
]

_BUILDER_PATHS = [
    "./cmd/builder",
    "./cmd/ocb",
    "./cmd/otelcol-builder",
]


def _missing_required_tool():
    """Report the first of go/git/gmake that is absent; True if one is."""
    required_tools = ["go", "git", "gmake"]
    for tool in required_tools:
        if not shutil.which(tool):
            print(f"❌ Required tool '{tool}' not found")
            return True
    return False


def _clone_source(version, temp_dir, build_dir):
    """Shallow-clone the contrib repository at ``v<version>``; True on success."""
    print("📥 Cloning OpenTelemetry Collector source...")
    result = subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            f"v{version}",
            "https://github.com/open-telemetry/opentelemetry-collector-contrib.git",
            build_dir,
        ],
        cwd=temp_dir,
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        print(f"❌ Failed to clone repository: {result.stderr}")
        return False
    return True


def _apply_sed_commands(sed_commands, build_dir):
    """Run each sed command on its file, when that file exists."""
    for cmd in sed_commands:
        file_path = os.path.join(build_dir, cmd[-1])
        if os.path.exists(file_path):
            full_cmd = cmd[:-1] + [file_path]
            subprocess.run(full_cmd, cwd=build_dir, check=False)
            print(f"   Applied: {' '.join(cmd)} to {cmd[-1]}")


def _patch_mk_files(build_dir):
    """OpenBSD: rewrite bash/find/xargs in every .mk file too."""
    # Also search for and modify any .mk files or other build files
    result = subprocess.run(
        ["find", ".", "-name", "*.mk"],
        cwd=build_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if not result.stdout:
        return
    mk_files = result.stdout.strip().split("\n")
    for mk_file in mk_files:
        if not mk_file.strip():
            continue
        for expression in _OPENBSD_MK_SED_EXPRESSIONS:
            subprocess.run(
                ["sed", "-i", expression, mk_file.strip()],
                cwd=build_dir,
                check=False,
            )


def _apply_openbsd_modifications(build_dir):
    """OpenBSD has no GNU find/xargs or bash by default: point at g* and sh."""
    print("🔧 Applying OpenBSD-specific modifications...")

    # Find all files that might reference bash
    print("   🔍 Searching for bash references...")
    result = subprocess.run(
        ["grep", "-r", "/bin/bash", "."],
        cwd=build_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.stdout:
        print(f"   Found bash references in: {result.stdout[:200]}...")

    _apply_sed_commands(_OPENBSD_SED_COMMANDS, build_dir)
    _patch_mk_files(build_dir)

    print("   ✓ OpenBSD modifications applied successfully")


def _apply_freebsd_modifications(build_dir):
    """FreeBSD: only the bash references need replacing."""
    print("🔧 Applying FreeBSD-specific modifications...")
    # FreeBSD has better GNU tool compatibility, so minimal changes needed
    # Just replace any bash references with sh for better compatibility
    _apply_sed_commands(_SH_SED_COMMANDS, build_dir)

    print("   ✓ FreeBSD modifications applied successfully")


def _apply_platform_modifications(platform_name, build_dir):
    """Apply platform-specific modifications using sed."""
    if platform_name == "openbsd":
        _apply_openbsd_modifications(build_dir)
    elif platform_name == "freebsd":
        _apply_freebsd_modifications(build_dir)


def _write_builder_config(build_dir, platform_name, version):
    """Write the minimal OCB config; returns its path."""
    # Create minimal builder config for BSD systems
    print("🔧 Creating minimal BSD-compatible build configuration...")
    builder_config = os.path.join(
        build_dir, "cmd", "otelcontribcol", "builder-config.yaml"
    )

    minimal_config = f"""# Ultra-minimal OpenTelemetry Collector configuration for {platform_name.upper()}
dist:
  module: github.com/open-telemetry/opentelemetry-collector-contrib/cmd/otelcontribcol
  name: otelcontribcol
  description: Ultra-minimal OpenTelemetry Collector for {platform_name.upper()}
  version: {version}
  output_path: _build

exporters:
  - gomod: go.opentelemetry.io/collector/exporter/debugexporter v{version}
  - gomod: go.opentelemetry.io/collector/exporter/otlpexporter v{version}

processors:
  - gomod: go.opentelemetry.io/collector/processor/batchprocessor v{version}

receivers:
  - gomod: go.opentelemetry.io/collector/receiver/otlpreceiver v{version}
"""

    with open(builder_config, "w", encoding="utf-8") as f:
        f.write(minimal_config)
    print("   ✓ Created minimal build configuration (OTLP + Prometheus only)")
    return builder_config


def _go_build_env():
    """The build environment, with every Go directory under ~/tmp."""
    # Set ALL Go directories to home filesystem to avoid space issues
    # Use HOME environment variable to work for any user
    home_dir = os.path.expanduser("~")
    go_build_base = os.path.join(home_dir, "tmp", "go-build-tmp")
    go_cache_dir = os.path.join(go_build_base, "cache")
    go_tmp_dir = os.path.join(go_build_base, "tmp")
    go_mod_cache_dir = os.path.join(go_build_base, "mod-cache")
    os.makedirs(go_cache_dir, exist_ok=True)
    os.makedirs(go_tmp_dir, exist_ok=True)
    os.makedirs(go_mod_cache_dir, exist_ok=True)

    build_env = os.environ.copy()
    build_env["GOCACHE"] = go_cache_dir
    build_env["GOTMPDIR"] = go_tmp_dir
    build_env["GOMODCACHE"] = go_mod_cache_dir
    build_env["TMPDIR"] = go_tmp_dir  # Critical: override system TMPDIR
    build_env["TMP"] = go_tmp_dir  # Additional temp override
    build_env["TEMP"] = go_tmp_dir  # Additional temp override
    build_env["GOPROXY"] = "direct"  # Reduce proxy overhead
    build_env["GOSUMDB"] = "off"  # Disable checksum verification to save space/time
    return build_env


def _remove_incompatible_components(build_dir, platform_name):
    """Remove BSD-incompatible components from components.go."""
    print(f"🔧 Removing {platform_name.upper()}-incompatible components...")
    components_file = os.path.join(build_dir, "cmd", "otelcontribcol", "components.go")

    if not os.path.exists(components_file):
        print(f"   ⚠️  Components file not found at {components_file}")
        return

    with open(components_file, "r", encoding="utf-8") as f:
        content = f.read()

    for imp in _INCOMPATIBLE_IMPORTS:
        content = content.replace(imp + "\n", "")
        content = content.replace("\t" + imp + "\n", "")

    for factory in _INCOMPATIBLE_FACTORIES:
        content = content.replace("\n\t\t" + factory, "")
        content = content.replace("\t\t" + factory + "\n", "")

    with open(components_file, "w", encoding="utf-8") as f:
        f.write(content)

    print("   ✓ Components file updated")


def _build_collector_directly(build_dir, build_env):
    """``go build`` the first collector directory found; None if there is none."""
    for collector_path in _COLLECTOR_PATHS:
        full_path = os.path.join(build_dir, collector_path.lstrip("./"))
        if not os.path.exists(full_path):
            continue
        print(f"   Found collector at: {collector_path}")

        # Check what's in the directory
        try:
            contents = os.listdir(full_path)
            print(f"   Directory contents: {contents}")
        except Exception:  # noqa: BLE001
            print("   Could not list directory contents")

        # Look for main.go or check if this is just a configuration directory
        main_go_path = os.path.join(full_path, "main.go")
        if os.path.exists(main_go_path):
            print("   Found main.go, building collector...")
        else:
            print("   No main.go found, this might be a config-only directory")
            # Try building from the root with the package path
            print(f"   Trying to build package {collector_path}...")
        os.makedirs(os.path.join(build_dir, "bin"), exist_ok=True)
        return subprocess.run(
            ["go", "build", "-o", "bin/otelcol-contrib", collector_path],
            cwd=build_dir,
            env=build_env,
            timeout=1800,  # 30 minute timeout
            check=False,
        )
    return None


def _generate_and_compile(builder_cmd, builder_config, build_dir, build_env, timeout):
    """Generate the collector sources with OCB, then compile them.

    Returns the compile result, or the generate result when generating failed.
    ``timeout`` applies to the compile only (None: no limit).
    """
    # Use the builder to create the collector
    result = subprocess.run(
        # nosemgrep: dangerous-subprocess-use-tainted-env-args -- builder_cmd is one of a fixed list of builder locations found on this machine
        [builder_cmd, "--config", builder_config, "--skip-compilation"],
        cwd=build_dir,
        env=build_env,
        check=False,
    )
    if result.returncode != 0:
        return result
    print("   ✓ Collector sources generated successfully")
    print("   🔧 Compiling the collector (this may take 20-40 minutes)...")

    # Now compile the generated sources with a longer timeout
    return subprocess.run(
        ["go", "build", "-o", "../bin/otelcol-contrib", "."],
        cwd=os.path.join(build_dir, "_build"),
        env=build_env,
        timeout=timeout,
        check=False,
    )


def _find_installed_builder():
    """Where ``go install`` put the builder, or None."""
    # Find the builder binary - it could be in several locations
    builder_locations = [
        "builder",  # if it's in PATH
        os.path.expanduser("~/go/bin/builder"),  # default GOPATH
        os.path.join(os.environ.get("GOPATH", ""), "bin", "builder"),  # custom GOPATH
        "/usr/local/go/bin/builder",  # system install
    ]

    for loc in builder_locations:
        if shutil.which(loc) or (loc != "builder" and os.path.exists(loc)):
            print(f"   Found builder at: {loc}")
            return loc
    return None


def _build_with_local_builder(build_dir, build_env, builder_config, result):
    """Build OCB from the checkout and use it; ``result`` if it cannot."""
    # Try to build the builder tool from source
    for builder_path in _BUILDER_PATHS:
        full_path = os.path.join(build_dir, builder_path.lstrip("./"))
        if not os.path.exists(full_path):
            continue
        print(f"   Found builder at: {builder_path}")
        ocb_result = subprocess.run(
            ["go", "build", "-o", "ocb", builder_path],
            cwd=build_dir,
            env=build_env,
            timeout=600,  # 10 minute timeout for builder
            check=False,
        )

        if ocb_result.returncode == 0:
            print("   ✓ OCB builder created successfully")
            result = _generate_and_compile(
                "./ocb", builder_config, build_dir, build_env, None
            )
        break
    return result


def _build_with_builder(build_dir, build_env, builder_config, result):
    """The OCB fallback; returns the new result (``result`` if untried)."""
    print("   ⚠️  Direct build failed, trying builder approach...")

    # First, try to use go install to get the ocb tool directly
    print("   Trying to install OCB tool...")
    ocb_install_result = subprocess.run(
        ["go", "install", "go.opentelemetry.io/collector/cmd/builder@latest"],
        cwd=build_dir,
        env=build_env,
        timeout=600,
        check=False,
    )

    if ocb_install_result.returncode != 0:
        print("   ⚠️  OCB install failed, trying local builder...")
        return _build_with_local_builder(build_dir, build_env, builder_config, result)

    print("   ✓ OCB tool installed successfully")
    builder_cmd = _find_installed_builder()
    if not builder_cmd:
        print("   ⚠️  Could not locate builder binary after installation")
        return None
    # 60 minute timeout for compilation
    return _generate_and_compile(
        builder_cmd, builder_config, build_dir, build_env, 3600
    )


def _compile_collector(build_dir, build_env, builder_config):
    """Build the collector; the last subprocess result, or None."""
    # Build the collector using Go directly instead of the complex Makefile
    print("🔧 Compiling OpenTelemetry Collector using Go builder...")
    print("   (Using simplified build process - this will take 5-10 minutes)...")

    # First, let's see what's available in the cmd directory
    cmd_dir = os.path.join(build_dir, "cmd")
    if os.path.exists(cmd_dir):
        available_cmds = os.listdir(cmd_dir)
        print(f"   Available commands: {available_cmds}")

    # First, try to build a collector directly
    result = _build_collector_directly(build_dir, build_env)
    if result is None or result.returncode != 0:
        result = _build_with_builder(build_dir, build_env, builder_config, result)
    return result


def _report_build_failure(result, version):
    """Explain a missing or failed build; True when there was one."""
    if result is None:
        print("   ❌ Could not find collector or builder source")
        return True

    if result.returncode != 0:
        print("❌ Build failed with compilation errors")
        print(
            f"   This may be due to platform-specific code issues in version {version}"
        )
        print("   The Python OpenTelemetry packages are installed and working.")
        print("   The OpenTelemetry Collector is optional - you can:")
        print("   1. Use Prometheus alone for metrics")
        print("   2. Try a different OTEL Collector version")
        print("   3. Use a pre-built binary from a different source")
        return True
    return False


def _otel_binaries_in(directory):
    """Paths of the files in ``directory`` whose name mentions otel."""
    if not os.path.exists(directory):
        return []
    return [
        os.path.join(directory, f)
        for f in os.listdir(directory)
        if "otel" in f.lower() and os.path.isfile(os.path.join(directory, f))
    ]


def _find_built_binary(build_dir):
    """The built collector binary, or None."""
    # Find the built binary - check multiple possible locations
    possible_paths = [
        os.path.join(build_dir, "bin", "otelcol-contrib"),
        os.path.join(build_dir, "_build", "otelcol-contrib"),
        os.path.join(build_dir, "otelcol-contrib"),
    ]

    # Also check bin directory for any otel binaries
    possible_paths += _otel_binaries_in(os.path.join(build_dir, "bin"))

    # Check _build directory too (OCB default output)
    possible_paths += _otel_binaries_in(os.path.join(build_dir, "_build"))

    for path in possible_paths:
        if os.path.exists(path) and os.path.isfile(path):
            print(f"   ✓ Found binary: {os.path.basename(path)} at {path}")
            return path
    return None


def _install_built_binary(binary_path, platform_name):
    """Copy the built collector into the system bin directory."""
    # Install to appropriate directory
    if platform_name == "freebsd" and os.path.exists("/usr/pkg/bin"):
        install_dir = "/usr/pkg/bin"
    else:
        install_dir = "/usr/local/bin"

    try:
        shutil.copy2(binary_path, os.path.join(install_dir, "otelcol-contrib"))
        # 0o755 -- standard /usr/local/bin permissions for an
        # installed binary; see comment near the prometheus
        # chmod block in install-telemetry.py for the CodeQL FP rationale.
        # nosemgrep: insecure-file-permissions -- an executable installed for every user needs 0755; codeql[py/overly-permissive-file] an installed program, executable by design
        os.chmod(os.path.join(install_dir, "otelcol-contrib"), 0o755)
        print(f"✅ OpenTelemetry Collector built and installed to {install_dir}")
        return True
    except PermissionError:
        print(f"⚠️  Need elevated privileges to install to {install_dir}")
        print(f"   Built binary is at: {binary_path}")
        print(f"   Run: sudo cp {binary_path} {install_dir}/")
        return False


def _build_in(build_dir, version, platform_name):
    """Patch, build and install from a fresh checkout at ``build_dir``."""
    _apply_platform_modifications(platform_name, build_dir)
    builder_config = _write_builder_config(build_dir, platform_name, version)
    build_env = _go_build_env()
    _remove_incompatible_components(build_dir, platform_name)

    result = _compile_collector(build_dir, build_env, builder_config)
    if _report_build_failure(result, version):
        return False

    binary_path = _find_built_binary(build_dir)
    if not binary_path or not os.path.exists(binary_path):
        bin_dir = os.path.join(build_dir, "bin")
        print(f"❌ Built binary not found in {bin_dir}")
        if os.path.exists(bin_dir):
            print(f"   Contents of bin directory: {os.listdir(bin_dir)}")
        return False

    return _install_built_binary(binary_path, platform_name)


def build_otel_collector_from_source(version, platform_name, arch):
    """Build OpenTelemetry Collector from source for BSD systems."""
    print("🔧 Building OpenTelemetry Collector from source...")
    print("   This requires Go, git, and may take 10-15 minutes...")

    # Check for required tools
    if _missing_required_tool():
        return False

    try:
        with tempfile.TemporaryDirectory() as temp_dir:
            # Set up build directory
            build_dir = os.path.join(temp_dir, "opentelemetry-collector-contrib")

            # Clone the repository
            if not _clone_source(version, temp_dir, build_dir):
                return False

            # Handle platform-specific modifications
            if platform_name not in BSD_PLATFORMS:
                print(
                    f"❌ Building from source not supported for platform: {platform_name}"
                )
                return False
            return _build_in(build_dir, version, platform_name)

    except subprocess.TimeoutExpired:
        print("❌ Build timed out after 30 minutes")
        return False
    except Exception as e:
        print(f"❌ Failed to build from source: {e}")
        return False
