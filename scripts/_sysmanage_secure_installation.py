#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
SysManage Secure Installation Script (Internal)
Initializes a fresh SysManage installation with a new admin user.
Inspired by mysql_secure_installation.

This is the internal Python script. Users should run:
  scripts/sysmanage_secure_installation

The wrapper script handles privilege elevation and virtual environment setup.
"""

import getpass
import contextlib
import os
import platform
import re
import secrets
import shutil
import string
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Add the project root to the path so we can import backend modules
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

# Also add the virtual environment's site-packages if available
venv_path = project_root / ".venv"
if venv_path.exists():
    site_packages = (
        venv_path
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )
    if site_packages.exists():
        sys.path.insert(0, str(site_packages))

try:
    import yaml
    from argon2 import PasswordHasher

    from alembic import command
    from alembic.config import Config
except ImportError as e:
    print(f"Error: Missing required dependency: {e}")
    print(
        "Please ensure you have activated the virtual environment and installed all dependencies."
    )
    print("Run: source .venv/bin/activate && pip install -r requirements.txt")
    sys.exit(1)

# Import backend modules for config loading
try:
    from backend.persistence import models
    from backend.persistence.db import SessionLocal, get_engine
except ImportError as e:
    print(f"Error importing backend modules: {e}")
    print(
        "Please ensure you are running this script from the SysManage project root directory."
    )
    sys.exit(1)


def is_valid_unix_username(username: str) -> bool:
    """
    Validate that a string is a valid Unix username.

    Valid usernames:
    - Start with a lowercase letter or underscore
    - Contain only lowercase letters, digits, underscores, and hyphens
    - Are 1-32 characters long

    Args:
        username: The username to validate

    Returns:
        True if valid, False otherwise
    """
    if not username:
        return False
    # POSIX portable username: starts with letter/underscore, alphanumeric/underscore/hyphen
    pattern = r"^[a-z_][a-z0-9_-]{0,31}\Z"
    return bool(re.match(pattern, username))


# Allowlist of safe directories for vault/bao binary
VAULT_SAFE_PATHS = [
    # Linux/Unix system paths
    "/usr/bin",
    "/usr/local/bin",
    "/usr/sbin",
    "/usr/local/sbin",
    "/opt/openbao/bin",
    "/opt/vault/bin",
    # User local paths (validated separately)
    ".local/bin",
]


def _in_unix_safe_dir(normalized: str) -> bool:
    """True when ``normalized`` lies in one of the VAULT_SAFE_PATHS."""
    for safe_dir in VAULT_SAFE_PATHS:
        if safe_dir.startswith("."):
            # Relative path like .local/bin - check if normalized ends with this pattern
            # after a user home directory
            if f"/{safe_dir}/" in normalized or normalized.endswith(f"/{safe_dir}"):
                return True
        elif normalized.startswith(safe_dir + os.sep) or normalized.startswith(
            safe_dir + "/"
        ):
            return True
    return False


def _in_windows_safe_dir(normalized: str) -> bool:
    """True when ``normalized`` is a standard Windows bao/vault location."""
    lower_path = normalized.lower()
    # Check for bao/vault in standard Windows locations
    if ("\\openbao\\" in lower_path or "\\vault\\" in lower_path) and (
        "\\program files\\" in lower_path or "\\program files (x86)\\" in lower_path
    ):
        return True
    # Also allow in user's AppData\Local\bin
    return "\\appdata\\local\\bin\\" in lower_path


def is_safe_vault_path(path: str) -> bool:
    """
    Validate that a vault/bao binary path is in a safe location.

    Args:
        path: Path to the vault/bao binary

    Returns:
        True if the path is in a known safe directory, False otherwise
    """
    if not path:
        return False

    # Normalize the path
    normalized = os.path.normpath(os.path.abspath(path))

    # Check Unix/Linux/macOS safe paths
    if _in_unix_safe_dir(normalized):
        return True

    # Check Windows paths
    return platform.system() == "Windows" and _in_windows_safe_dir(normalized)


def check_elevated_privileges():
    """Check if the script is running with elevated privileges."""
    system = platform.system()

    if system in ["Linux", "Darwin", "FreeBSD", "OpenBSD", "NetBSD"]:
        # Unix-like systems
        if os.geteuid() != 0:
            print("Error: This script must be run with elevated privileges.")
            print("Please run: sudo scripts/sysmanage_secure_installation")
            sys.exit(1)
    elif system == "Windows":
        # Windows
        try:
            import ctypes

            if not ctypes.windll.shell32.IsUserAnAdmin():
                print("Error: This script must be run with Administrator privileges.")
                print("Please run this script as Administrator.")
                sys.exit(1)
        except Exception:
            print("Warning: Could not verify Administrator privileges on Windows.")
            print("Please ensure you are running as Administrator.")
    else:
        print(
            f"Warning: Unknown operating system '{system}'. Cannot verify privileges."
        )


def validate_email(email):
    """Validate email format."""
    pattern = r"^[\w\.-]+@[\w\.-]+\.\w+\Z"
    return re.match(pattern, email) is not None


def get_make_command():
    """Get the appropriate make command for the current platform."""
    system = platform.system()

    # On BSD systems, prefer gmake if available for GNU Make compatibility
    if system in ["OpenBSD", "FreeBSD", "NetBSD"]:
        try:
            # Check if gmake is available
            subprocess.run(
                ["gmake", "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return "gmake"
        except (
            subprocess.CalledProcessError,
            FileNotFoundError,
            subprocess.TimeoutExpired,
        ):
            # Fall back to make if gmake is not available
            return "make"

    # For Linux, macOS, and other systems, use make
    return "make"


def get_original_user():
    """Get the original user who invoked sudo/doas, if running under elevated privileges."""
    # Check for explicitly passed original user (for doas)
    # Validate to prevent command injection via environment variables
    original_user = os.environ.get("ORIGINAL_USER")
    if original_user and is_valid_unix_username(original_user):
        return original_user

    # Check if running under sudo
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and is_valid_unix_username(sudo_user):
        return sudo_user

    # Check if running under doas (OpenBSD/FreeBSD)
    doas_user = os.environ.get("DOAS_USER")
    if doas_user and is_valid_unix_username(doas_user):
        return doas_user

    # Fall back to current user
    if platform.system() == "Windows":
        username = os.environ.get("USERNAME", "user")
        # Windows usernames can contain more characters, but validate basic sanity
        if username and re.match(r"^[\w\.-]{1,64}\Z", username):
            return username
        return "user"
    else:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_name


def _chown_tree(top, uid, gid):
    """Recursively chown ``top`` and everything under it, ignoring failures."""
    for root, dirs, files in os.walk(top):
        with contextlib.suppress(Exception):
            os.chown(root, uid, gid)
        for d in dirs:
            with contextlib.suppress(Exception):
                os.chown(os.path.join(root, d), uid, gid)
        for f in files:
            with contextlib.suppress(Exception):
                os.chown(os.path.join(root, f), uid, gid)


def fix_file_ownership(file_path):
    """Fix file ownership to the original user if running under sudo/doas."""
    # Windows doesn't need ownership fixing (no sudo/doas concept)
    if platform.system() == "Windows":
        return

    try:
        original_user = get_original_user()
        elevated_user = (
            os.environ.get("SUDO_USER")
            or os.environ.get("DOAS_USER")
            or os.environ.get("ORIGINAL_USER")
        )

        if elevated_user and original_user:
            import pwd

            # Get user and group info
            user_info = pwd.getpwnam(original_user)
            uid = user_info.pw_uid
            gid = user_info.pw_gid

            # Change ownership back to original user
            # If it's a directory, recursively fix all contents
            if os.path.isdir(file_path):
                print(
                    f"  Fixing ownership of {file_path} and contents to {original_user}"
                )
                _chown_tree(file_path, uid, gid)
            else:
                os.chown(file_path, uid, gid)
                print(f"  Fixed ownership of {file_path} to {original_user}")

    except Exception as e:
        print(f"  Warning: Could not fix ownership of {file_path}: {e}")


def setup_netbsd_gcc14_libstdcpp():
    """Create libstdc++.so.9 symlink for NetBSD GCC 14 compatibility."""
    if platform.system() != "NetBSD":
        return

    print("\n--- Setting up NetBSD GCC 14 libstdc++ compatibility ---")

    gcc14_lib = Path("/usr/pkg/gcc14/lib")
    if not gcc14_lib.exists():
        print("  GCC 14 not found at /usr/pkg/gcc14, skipping symlink setup")
        return

    symlink_path = gcc14_lib / "libstdc++.so.9"
    target = "libstdc++.so.7.33"

    if symlink_path.exists() or symlink_path.is_symlink():
        print("  libstdc++.so.9 symlink already exists")
        return

    try:
        print(f"  Creating symlink: {symlink_path} -> {target}")
        symlink_path.symlink_to(target)
        print("  ✅ Symlink created successfully")
    except PermissionError:
        print("  ❌ Permission denied. Please run manually:")
        print(f"     sudo ln -s {target} {symlink_path}")
        sys.exit(1)
    except Exception as e:
        print(f"  ⚠️ Warning: Could not create symlink: {e}")


def fix_pip_cache_permissions():
    """Fix pip cache directory permissions on Linux/macOS."""
    system = platform.system()

    # Only needed on Unix-like systems
    if system not in ["Linux", "Darwin"]:
        return

    # Only needed when running as root
    try:
        if os.geteuid() != 0:
            return
    except AttributeError:
        # geteuid not available on this platform
        return

    try:
        # Get the original user's home directory
        original_user = get_original_user()
        if not original_user:
            return

        import pwd

        user_info = pwd.getpwnam(original_user)
        user_home = user_info.pw_dir
        uid = user_info.pw_uid
        gid = user_info.pw_gid

        # Fix pip cache directory ownership
        if system == "Darwin":
            cache_base = os.path.join(user_home, "Library", "Caches")
            pip_cache_dir = os.path.join(cache_base, "pip")
        else:
            cache_base = os.path.join(user_home, ".cache")
            pip_cache_dir = os.path.join(cache_base, "pip")

        # Ensure parent directories exist and have correct ownership
        for parent_dir in [cache_base, pip_cache_dir]:
            if not os.path.exists(parent_dir):
                print(f"  Creating {parent_dir} with correct ownership...")
                os.makedirs(parent_dir, exist_ok=True)
                os.chown(parent_dir, uid, gid)

        if os.path.exists(pip_cache_dir):
            print(f"  Fixing pip cache permissions at {pip_cache_dir}...")
            # Recursively fix ownership
            _chown_tree(pip_cache_dir, uid, gid)
            print("  Pip cache permissions fixed")
        else:
            # Create the directory with correct ownership so pip won't complain
            print("  Creating pip cache directory with correct ownership...")
            os.makedirs(pip_cache_dir, exist_ok=True)
            os.chown(pip_cache_dir, uid, gid)
    except Exception as e:
        # Don't fail the installation if this doesn't work
        print(f"  Note: Could not fix pip cache permissions: {e}")


def run_make_install_dev():
    """Run make install-dev to set up dependencies."""
    print("\n--- Installing Development Dependencies ---")

    # Fix pip cache permissions first (Linux/macOS only)
    fix_pip_cache_permissions()

    # Set up NetBSD GCC 14 libstdc++ symlink first (requires root)
    setup_netbsd_gcc14_libstdcpp()

    make_cmd = get_make_command()
    print(f"This will run '{make_cmd} install-dev' to install Python dependencies,")
    print("set up the virtual environment, and install OpenBAO if needed.")

    input("\nPress Enter to continue or Ctrl+C to cancel...")

    try:
        print(f"Running {make_cmd} install-dev...")
        print("(This may take several minutes and may prompt for sudo password...)")

        # Preserve user's PATH to ensure tools like 'bao' are found
        env = os.environ.copy()
        original_user = (
            os.environ.get("SUDO_USER")
            or os.environ.get("DOAS_USER")
            or os.environ.get("ORIGINAL_USER")
        )
        if original_user:
            # Get the user's home directory
            import pwd

            try:
                user_info = pwd.getpwnam(original_user)
                user_home = user_info.pw_dir

                # Add ~/.local/bin to PATH if not already present
                current_path = env.get("PATH", "")
                local_bin = os.path.join(user_home, ".local", "bin")
                if local_bin not in current_path:
                    env["PATH"] = f"{local_bin}:{current_path}"

            except (KeyError, ImportError):
                pass  # Fall back to default environment

        result = subprocess.run(
            [make_cmd, "install-dev"], cwd=project_root, text=True, env=env, check=False
        )

        if result.returncode != 0:
            print(
                f"Error: make install-dev failed with return code {result.returncode}"
            )
            sys.exit(1)

        print("Dependencies installed successfully!")

        # Fix pip cache permissions again after install-dev (in case pip recreated the cache)
        fix_pip_cache_permissions()

    except Exception as e:
        print(f"Error running make install-dev: {e}")
        sys.exit(1)


def generate_secure_db_password(length=32):
    """Generate a secure random password for the database."""
    # Use alphanumeric characters (avoid special chars for DB compatibility)
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def update_postgres_user_password(username, password):
    """Update the PostgreSQL user's password using psql."""
    try:
        # Use sudo -u postgres to run psql as the postgres user
        sql_command = f"ALTER USER {username} PASSWORD '{password}';"
        result = subprocess.run(
            ["sudo", "-H", "-u", "postgres", "psql", "-c", sql_command],
            capture_output=True,
            text=True,
            check=False,
        )

        if result.returncode == 0:
            print("  PostgreSQL password updated successfully.")
            return True
        else:
            print(f"  Failed to update PostgreSQL password: {result.stderr}")
            return False
    except Exception as e:
        print(f"  Error updating PostgreSQL password: {e}")
        return False


def get_database_config():
    """Prompt for database configuration."""
    print("\n--- Database Configuration ---")

    while True:
        host = input("Database host [localhost]: ").strip() or "localhost"
        port = input("Database port [5432]: ").strip() or "5432"
        try:
            port = int(port)
            break
        except ValueError:
            print("Invalid port number. Please enter a valid integer.")

    database = input("Database name [sysmanage]: ").strip() or "sysmanage"
    username = input("Database username [sysmanage]: ").strip() or "sysmanage"

    while True:
        password = getpass.getpass("Database password: ")
        if password:
            break
        print("Password cannot be empty.")

    return {
        "host": host,
        "port": port,
        "database": database,
        "username": username,
        "password": password,
    }


def test_database_connection(db_config):
    """Test database connectivity."""
    try:
        import psycopg

        conn_str = (
            f"host={db_config['host']} "
            f"port={db_config['port']} "
            f"dbname={db_config['database']} "
            f"user={db_config['username']} "
            f"password={db_config['password']}"
        )

        conn = psycopg.connect(conn_str)
        conn.close()
        return True
    except ImportError:
        print(
            "Error: psycopg not installed. This should have been installed by make install-dev."
        )
        return False
    except Exception as e:
        print(f"Database connection failed: {e}")
        return False


def update_database_config(config_path, db_config):
    """Update configuration file with database settings."""
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        # Update database configuration
        if "database" not in config:
            config["database"] = {}

        config["database"].update(
            {
                "host": db_config["host"],
                "port": db_config["port"],
                "database": db_config["database"],
                "username": db_config["username"],
                "password": db_config["password"],
            }
        )

        # Write updated config
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.dump(config, f, default_flow_style=False, sort_keys=False)

        print("  Database configuration updated successfully.")

    except Exception as e:
        print(f"Error updating database configuration: {e}")
        sys.exit(1)


_PLACEHOLDER_DB_PASSWORDS = [
    "CHANGE_ME_PLEASE!",
    "changeme",
    "password",
    "GENERATE_NEW_PASSWORD",
]


def _required_db_fields(db_config):
    """The fields a usable ``database:`` block must carry."""
    # Check for the correct field names used in sysmanage.yaml
    required_fields = ["host", "port", "password"]
    db_name_field = "name" if "name" in db_config else "database"
    user_field = "user" if "user" in db_config else "username"

    # Add the name and user fields to required check
    if db_name_field in db_config:
        required_fields.append(db_name_field)
    if user_field in db_config:
        required_fields.append(user_field)
    return required_fields


def _db_password_is_placeholder(db_config):
    """True (and say so) when the configured password is a placeholder."""
    if "password" not in db_config:
        return False
    if db_config["password"] not in _PLACEHOLDER_DB_PASSWORDS:
        return False
    print("  Detected placeholder database password - will generate secure password")
    return True


def _normalized_db_config(db_config):
    """The ``database:`` block with the field names the connection test uses."""
    return {
        "host": db_config["host"],
        "port": db_config["port"],
        "database": db_config.get("name", db_config.get("database")),
        "username": db_config.get("user", db_config.get("username")),
        "password": db_config["password"],
    }


def _rotate_db_password(config_path, normalized_config):
    """Set a fresh password on the DB user and save it; True on success."""
    print("  Generating secure database password...")
    new_password = generate_secure_db_password()

    print("  Updating PostgreSQL password for database user...")
    if not update_postgres_user_password(normalized_config["username"], new_password):
        print("  Error: Failed to update PostgreSQL password.")
        print("  Please ensure PostgreSQL is running and you have sudo access.")
        return False

    # Update the config with new password
    normalized_config["password"] = new_password

    # Test connection with new password
    print("  Testing database connection with new password...")
    if test_database_connection(normalized_config):
        print("  Database connection successful with new password!")
        # Update the YAML file
        update_database_config(config_path, normalized_config)
        return True
    print("  Error: Connection failed even after updating password.")
    print("  You may need to manually configure the database.")
    return False


def _existing_db_config_works(config_path, db_config, password_is_placeholder):
    """Test (and if need be repair) the existing config; True when it works."""
    print("  Testing existing database configuration...")
    # Normalize the config for the connection test
    normalized_config = _normalized_db_config(db_config)

    # If password is a placeholder or connection fails, generate new password
    connection_failed = not test_database_connection(normalized_config)

    if not (password_is_placeholder or connection_failed):
        print("  Database connection successful!")
        return True
    if connection_failed:
        print("  Database connection failed with existing configuration.")
    return _rotate_db_password(config_path, normalized_config)


def _configure_database_interactively(config_path):
    """Ask for database settings until they work; exits when the user gives up."""
    print("\nDatabase configuration is needed.")
    while True:
        choice = (
            input("Do you want me to help configure the database settings? (yes/no): ")
            .strip()
            .lower()
        )
        if choice in ["yes", "y"]:
            db_config = get_database_config()

            print("  Testing database connection...")
            if test_database_connection(db_config):
                print("  Database connection successful!")
                update_database_config(config_path, db_config)
                return
            print(
                "  Connection failed. Please check your database settings and try again."
            )
            retry = (
                input("Would you like to try different settings? (yes/no): ")
                .strip()
                .lower()
            )
            if retry not in ["yes", "y"]:
                print("Database setup cancelled.")
                sys.exit(1)
        elif choice in ["no", "n"]:
            print(
                "Error: Database connectivity is required for SysManage installation."
            )
            print("Please configure your database settings in the YAML file manually.")
            sys.exit(1)
        else:
            print("Please answer 'yes' or 'no'.")


def check_database_connectivity():
    """Check database connectivity and configure if needed."""
    print("\n--- Checking Database Connectivity ---")

    config_path = get_config_file_path()
    if not config_path:
        print("Error: Could not find configuration file.")
        sys.exit(1)

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        # Check if database config exists
        db_config = config.get("database", {})
        required_fields = _required_db_fields(db_config)

        # Check if password is a placeholder that needs to be changed
        password_is_placeholder = _db_password_is_placeholder(db_config)

        if not all(key in db_config for key in required_fields):
            print("  Database configuration is incomplete or missing.")
            print(f"  Found fields: {list(db_config.keys())}")
            print(f"  Required fields: {required_fields}")
        elif _existing_db_config_works(config_path, db_config, password_is_placeholder):
            return

        # Offer to configure database
        _configure_database_interactively(config_path)

    except Exception as e:
        print(f"Error checking database connectivity: {e}")
        sys.exit(1)


def _inspect_database(engine):
    """(existing table names, current alembic revision or None), reported."""
    from sqlalchemy import text

    with engine.begin() as connection:
        # Get all existing tables
        result = connection.execute(text("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                AND table_type = 'BASE TABLE'
            """))
        existing_tables = [row[0] for row in result]

        # Check if alembic_version table exists and get current revision
        has_alembic_version = "alembic_version" in existing_tables
        current_revision = None

        if has_alembic_version:
            try:
                rev_result = connection.execute(
                    text("SELECT version_num FROM alembic_version")
                )
                row = rev_result.fetchone()
                current_revision = row[0] if row else None
            except Exception:
                _ = None  # empty-except: failure here is non-fatal

        print(f"  Found {len(existing_tables)} tables in database")
        if has_alembic_version and current_revision:
            print(f"  Current alembic revision: {current_revision}")
        elif has_alembic_version:
            print("  Alembic version table exists but is empty")
        else:
            print("  No alembic version tracking found")
    return existing_tables, current_revision


def _choose_migration_strategy(existing_tables, current_revision):
    """Pick the strategy (stamp, upgrade or clean) from the database state."""
    expected_tables = [
        "user",
        "host",
        "secret",
        "host_certificates",
    ]  # Core tables we expect
    has_core_tables = any(table in existing_tables for table in expected_tables)

    if has_core_tables and not current_revision:
        print(
            "  Strategy: Existing database detected, synchronizing alembic tracking..."
        )
        # Database has tables but no proper alembic tracking - stamp it
        return "stamp"
    if existing_tables and current_revision:
        print(
            "  Strategy: Database properly tracked, running incremental migrations..."
        )
        # Database is properly tracked - just run normal upgrade
        return "upgrade"
    print("  Strategy: Empty or incomplete database, running full migration...")
    # Empty database or problematic state - clean slate
    return "clean"


def _alembic_environment():
    """os.environ plus DATABASE_URL from sysmanage.yaml, for the alembic runs."""
    # Set DATABASE_URL environment variable to match sysmanage config
    # This ensures alembic uses the same database as our script
    config_path = get_config_file_path()
    database_url = None
    if config_path:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        db_config = config.get("database", {})
        host = db_config.get("host", "localhost")
        port = db_config.get("port", 5432)
        database = db_config.get("name", db_config.get("database", "sysmanage"))
        username = db_config.get("user", db_config.get("username", "sysmanage"))
        password = db_config.get("password", "")

        database_url = f"postgresql://{username}:{password}@{host}:{port}/{database}"
        print(
            f"  Setting DATABASE_URL for alembic: postgresql://{username}:***@{host}:{port}/{database}"
        )
    else:
        print("  Warning: Could not determine database URL from config")

    # Set up environment for subprocess
    env = os.environ.copy()
    if database_url:
        env["DATABASE_URL"] = database_url
    return env


def _run_migration_command(cmd, env):
    """Run one migration command from the project root, output captured."""
    return subprocess.run(
        cmd,
        cwd=project_root,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _migrate_stamp(_engine, _existing_tables, env):
    print("Synchronizing alembic tracking with existing database...")
    result = _run_migration_command(
        [sys.executable, "-m", "alembic", "stamp", "head"], env
    )
    if result.returncode == 0:
        print("  Database tracking synchronized successfully!")
    else:
        print(f"  Failed to stamp database: {result.stderr}")
        sys.exit(1)
    return result


def _migrate_upgrade(_engine, _existing_tables, env):
    print("Running incremental database migrations...")
    make_cmd = get_make_command()
    result = _run_migration_command([make_cmd, "migrate"], env)
    if result.returncode == 0:
        print("  Incremental migrations completed successfully!")
    else:
        print(f"  Migration failed: {result.stderr}")
        sys.exit(1)
    return result


def _drop_existing_tables(engine, existing_tables):
    """Drop every table found, reporting (not failing on) each one that won't go."""
    from sqlalchemy import DDL

    with engine.begin() as connection:
        for table in existing_tables:
            try:
                # Use SQLAlchemy's quoted identifier to prevent SQL injection
                drop_stmt = DDL(f'DROP TABLE IF EXISTS "{table}" CASCADE')
                connection.execute(drop_stmt)
                print(f"  Dropped existing table: {table}")
            except Exception as e:
                print(f"  Warning: Could not drop {table}: {e}")


def _migrate_clean(engine, existing_tables, env):
    print("Performing clean database migration...")

    # Clean up any existing tables
    _drop_existing_tables(engine, existing_tables)

    # Use the comprehensive migration specifically
    print("  Running comprehensive database migration from scratch...")
    # Use python -m alembic to ensure we use the virtual environment's alembic
    result = _run_migration_command(
        [sys.executable, "-m", "alembic", "upgrade", "head"], env
    )
    if result.returncode == 0:
        print("  Comprehensive migration completed successfully!")
    else:
        print(f"  Migration failed: {result.stderr}")
        print(f"  STDOUT: {result.stdout}")
        sys.exit(1)
    return result


_MIGRATION_STRATEGIES = {
    "stamp": _migrate_stamp,
    "upgrade": _migrate_upgrade,
    "clean": _migrate_clean,
}


def run_database_migrations():
    """Run database migrations, handling existing databases intelligently."""
    print("\n--- Running Database Migrations ---")

    try:
        engine = get_engine()

        # Check current database state
        print("Analyzing current database state...")
        existing_tables, current_revision = _inspect_database(engine)

        # Determine strategy based on database state
        strategy = _choose_migration_strategy(existing_tables, current_revision)

        env = _alembic_environment()

        # Execute strategy
        result = _MIGRATION_STRATEGIES[strategy](engine, existing_tables, env)

        # Show final output if there is any
        if result.stdout:
            print("Migration output:")
            for line in result.stdout.split("\n"):
                if line.strip():
                    print(f"  {line}")
    except Exception as e:
        print(f"Error running database migrations: {e}")
        sys.exit(1)


def get_user_input():
    """Prompt for initial admin user information."""
    print("\n" + "=" * 60)
    print("SysManage Secure Installation")
    print("=" * 60)
    print("\nThis script will initialize a fresh SysManage installation.")
    print("It will:")
    print("  1. Install development dependencies")
    print("  2. Check database connectivity")
    print("  3. Generate new security keys")
    print("  4. Drop and recreate all database tables")
    print("  5. Run database migrations")
    print("  6. Initialize OpenBAO vault (if available)")
    print("  7. Install telemetry stack (optional)")
    print("  8. Create an initial admin user")
    print("\nWARNING: This will DELETE all existing data!")

    confirm = input("\nDo you want to continue? (yes/no): ").strip().lower()
    if confirm != "yes":
        print("Installation cancelled.")
        sys.exit(0)

    print("\n--- Initial Admin User Setup ---")

    # Get email
    email = _prompt_admin_email()

    # Get password (without echo)
    password = _prompt_admin_password()

    # Get first name
    first_name = _prompt_non_empty("First name: ", "First name cannot be empty.")

    # Get last name
    last_name = _prompt_non_empty("Last name: ", "Last name cannot be empty.")

    deployment_mode, self_service = _prompt_deployment_mode()

    return {
        "email": email,
        "password": password,
        "first_name": first_name,
        "last_name": last_name,
        "deployment_mode": deployment_mode,
        "self_service_provisioning": self_service,
    }


def _prompt_admin_email():
    """Ask until a valid email address is given."""
    while True:
        email = input("Admin email address: ").strip()
        if validate_email(email):
            return email
        print("Invalid email format. Please try again.")


def _prompt_admin_password():
    """Ask (without echo) until a long-enough, confirmed password is given."""
    while True:
        password = getpass.getpass("Admin password: ")
        if len(password) < 8:
            print("Password must be at least 8 characters long.")
            continue
        password_confirm = getpass.getpass("Confirm password: ")
        if password != password_confirm:
            print("Passwords do not match. Please try again.")
            continue
        return password


def _prompt_non_empty(prompt, complaint):
    """Ask until a non-blank answer is given."""
    while True:
        answer = input(prompt).strip()
        if answer:
            return answer
        print(complaint)


def _prompt_deployment_mode():
    """(deployment mode, self-service provisioning) as chosen by the user."""
    # Phase 13.1.G: deployment mode. Homelab keeps the single-prompt simplicity
    # (one implicit tenant); SaaS turns on the multi-tenancy control plane
    # (database-per-tenant). Federated / air-gap roles are NOT chosen here -- they
    # are server-role settings configured later in the UI, and are independent of
    # (and mutually exclusive with) multi-tenancy.
    print("\n--- Deployment Mode ---")
    print("  1. Homelab / on-prem (default) -- single tenant, simplest setup")
    print("  2. SaaS / multi-tenant control plane -- host isolated tenants,")
    print("     one database per tenant (opt-in; advanced)")
    mode_choice = input("Deployment mode [1]: ").strip() or "1"

    self_service = False
    if mode_choice == "2":
        deployment_mode = "saas"
        print(
            "\n  Multi-tenancy will be ENABLED. The local database doubles as the"
            "\n  control-plane registry; tenant databases are provisioned later"
            "\n  through the control plane (never written to this YAML)."
        )
        ss = (
            input("  Enable self-service tenant provisioning? (yes/no) [no]: ")
            .strip()
            .lower()
        )
        self_service = ss in ("yes", "y")
    else:
        deployment_mode = "homelab"
    return deployment_mode, self_service


def drop_all_tables(config):
    """Drop all tables properly while preserving migration system integrity."""
    print("\n--- Dropping existing database tables ---")

    try:
        # Import text for raw SQL execution
        from sqlalchemy import text

        # Get the engine instance
        engine = get_engine()

        # Use a separate connection to ensure we see the same state as alembic will
        with engine.begin() as connection:
            current_schema = connection.execute(
                text("SELECT current_schema()")
            ).scalar()
            print(f"  Current schema: {current_schema}")

            # Get all table names including system tables
            result = connection.execute(text("""
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                AND table_type = 'BASE TABLE'
                ORDER BY table_name
            """))
            table_names = [row[0] for row in result]

            print(f"  Found {len(table_names)} tables in public schema:")
            for table_name in table_names:
                print(f"    - {table_name}")

            if table_names:
                # Drop tables in dependency order (reverse of typical creation order)
                # This helps avoid foreign key constraint issues
                print("  Dropping tables with CASCADE...")

                for table_name in table_names:
                    try:
                        print(f"  Dropping table: {table_name}")
                        # Use SQLAlchemy's quoted identifier to prevent SQL injection
                        from sqlalchemy import DDL

                        drop_stmt = DDL(f'DROP TABLE IF EXISTS "{table_name}" CASCADE')
                        connection.execute(drop_stmt)
                    except Exception as e:
                        print(f"    Warning: Could not drop table {table_name}: {e}")

                print("  All tables dropped successfully.")
            else:
                print("  No tables found to drop.")

            # Force a connection refresh to ensure subsequent queries see the changes
            # This addresses potential transaction isolation issues
            connection.execute(text("SELECT 1"))  # Force a round-trip

    except Exception as e:
        print(f"Error dropping tables: {e}")
        sys.exit(1)


def run_alembic_migrations():
    """Run alembic migrations to create fresh database schema."""
    print("\n--- Running database migrations ---")

    try:
        # Create alembic configuration
        alembic_ini_path = project_root / "alembic.ini"
        if not alembic_ini_path.exists():
            print(f"Error: alembic.ini not found at {alembic_ini_path}")
            sys.exit(1)

        alembic_cfg = Config(str(alembic_ini_path))

        # Run migrations
        print("  Running migrations to latest version...")
        command.upgrade(alembic_cfg, "head")
        print("  Database schema created successfully.")

    except Exception as e:
        print(f"Error running migrations: {e}")
        sys.exit(1)


def generate_security_keys():
    """Generate new salt and JWT secret."""
    print("\n--- Generating security keys ---")

    # Generate salt (32 bytes, hex encoded)
    salt = secrets.token_hex(32)

    # Generate JWT secret (64 bytes, URL-safe base64 encoded)
    jwt_secret = secrets.token_urlsafe(64)

    print("  Generated new salt and JWT secret.")

    return salt, jwt_secret


def get_config_file_path():
    """Get the actual config file path, checking multiple locations."""
    # Check system config locations first
    if platform.system() == "Windows":
        system_paths = [r"C:\ProgramData\SysManage\sysmanage.yaml"]
    else:
        system_paths = ["/etc/sysmanage.yaml"]

    # Add development/local paths
    local_paths = [
        "sysmanage.yaml",
        "sysmanage-dev.yaml",
        os.path.expanduser("~/sysmanage.yaml"),
    ]

    # Check all paths
    for path in system_paths + local_paths:
        if os.path.exists(path):
            return path

    return None


def _apply_security_keys(config, salt, jwt_secret):
    """Store the new keys in ``config`` and drop the deprecated admin fields."""
    # Update security section
    if "security" not in config:
        config["security"] = {}

    config["security"]["password_salt"] = salt
    config["security"]["jwt_secret"] = jwt_secret

    # Remove deprecated admin credentials (admin user is now created via the installation script)
    if "admin_userid" in config["security"]:
        del config["security"]["admin_userid"]
        print("  Removed deprecated admin_userid from config")
    if "admin_password" in config["security"]:
        del config["security"]["admin_password"]
        print("  Removed deprecated admin_password from config")


def _command_works(cmd):
    """True when ``cmd`` runs and exits 0 (used to probe doas / sudo -n)."""
    try:
        subprocess.run(cmd, check=True, capture_output=True)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def _detect_privilege_command():
    """The privilege command (doas or sudo) that works without a prompt, or None."""
    # On the BSDs ``doas`` is tried first; when it is unavailable /
    # unauthorized we fall through to the sudo probe.  Neither available --
    # the caller handles ``None`` by exiting with a clear message.
    if platform.system() in ["OpenBSD", "FreeBSD", "NetBSD"] and _command_works(
        ["doas", "true"]
    ):
        return "doas"
    if _command_works(["sudo", "-n", "true"]):
        return "sudo"
    return None


def _copy_config_with_privileges(tmp_path, config_path):
    """Copy the staged config into place via doas/sudo; exits on failure."""
    # Detect privilege escalation command
    priv_cmd = _detect_privilege_command()
    if not priv_cmd:
        print("Error: No privilege escalation method available (doas/sudo).")
        print("Please run with appropriate privileges or copy the config manually.")
        sys.exit(1)

    print(f"  Using {priv_cmd} to update configuration file...")
    result = subprocess.run(
        [priv_cmd, "cp", tmp_path, config_path],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode == 0:
        print("  Configuration updated successfully with elevated privileges.")
    else:
        print(f"Error updating configuration with {priv_cmd}: {result.stderr}")
        sys.exit(1)


def _write_config_with_privileges(config, config_path):
    """Write ``config`` to a root-owned path via a temporary file and doas/sudo."""
    print("  Requires elevated privileges to update system config file...")

    # Create temporary file with updated config
    import tempfile

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".yaml", delete=False
    ) as tmp_file:
        yaml.dump(config, tmp_file, default_flow_style=False, sort_keys=False)
        tmp_path = tmp_file.name

    try:
        _copy_config_with_privileges(tmp_path, config_path)
    finally:
        # Clean up temporary file
        with contextlib.suppress(Exception):
            os.unlink(tmp_path)


def update_config_file(salt, jwt_secret):
    """Update the configuration file with new security keys."""
    print("\n--- Updating configuration file ---")

    # Find the config file
    config_path = get_config_file_path()
    if not config_path:
        print("Error: Could not find configuration file.")
        print(
            "Searched locations: /etc/sysmanage.yaml, ./sysmanage.yaml, ~/sysmanage.yaml"
        )
        sys.exit(1)

    print(f"  Using config file: {config_path}")

    try:
        # Load existing config
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        _apply_security_keys(config, salt, jwt_secret)

        # Try to write directly first
        try:
            with open(config_path, "w", encoding="utf-8") as f:
                yaml.dump(config, f, default_flow_style=False, sort_keys=False)
            print("  Configuration updated successfully.")
        except PermissionError:
            # If permission denied, use privilege escalation
            _write_config_with_privileges(config, config_path)

    except Exception as e:
        print(f"Error updating configuration: {e}")
        sys.exit(1)


def _find_vault_binary_windows():
    """The bao/vault binary on Windows: PATH first, then the usual folders."""
    # Check for bao/vault in PATH first
    for cmd in ["bao.exe", "bao", "vault.exe", "vault"]:
        binary_path = shutil.which(cmd)
        if (
            binary_path
            and os.path.exists(binary_path)
            and is_safe_vault_path(binary_path)
        ):
            return binary_path

    # Check common Windows locations
    common_paths = [
        os.path.expanduser(r"~\AppData\Local\bin\bao.exe"),
        r"C:\Program Files\OpenBAO\bao.exe",
        r"C:\Program Files (x86)\OpenBAO\bao.exe",
    ]
    for path in common_paths:
        if os.path.exists(path) and is_safe_vault_path(path):
            return path
    return None


def _bao_in_user_home():
    """bao under the original (pre-sudo) user's ~/.local/bin, if it is there."""
    # Get the original user's home directory (before sudo)
    original_user = get_original_user()
    try:
        import pwd

        user_info = pwd.getpwnam(original_user)
        user_home = user_info.pw_dir
        bao_path = os.path.join(user_home, ".local", "bin", "bao")
        if os.path.exists(bao_path) and is_safe_vault_path(bao_path):
            return bao_path
    except Exception as e:
        print(f"  Debug: Could not check user home for bao: {e}")
    return None


def _which_safe_binary(cmd):
    """``which cmd``, expanded, when it names an existing binary in a safe place."""
    result = subprocess.run(["which", cmd], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return None
    binary_path = result.stdout.strip()
    if not binary_path:
        return None
    # Expand ~ if present (which sometimes returns unexpanded paths)
    expanded_path = os.path.expanduser(binary_path)
    if os.path.exists(expanded_path) and is_safe_vault_path(expanded_path):
        return expanded_path
    return None


def _find_vault_binary_unix():
    """The bao/vault binary on Linux, BSD or macOS."""
    # Check for bao in original user's home directory first
    bao_path = _bao_in_user_home()
    if bao_path:
        return bao_path

    # Check system PATH
    for cmd in ["bao", "vault"]:
        try:
            found = _which_safe_binary(cmd)
            if found:
                return found
        except Exception:  # noqa: BLE001
            _ = None  # empty-except: failure here is non-fatal
    return None


def find_vault_binary():
    """Find OpenBAO or Vault binary."""
    if platform.system() == "Windows":
        # Windows-specific search
        return _find_vault_binary_windows()
    # Unix-like systems (Linux, BSD, macOS)
    return _find_vault_binary_unix()


def install_telemetry_stack():
    """Install OpenTelemetry and Prometheus for performance monitoring."""
    print("\n--- Installing Telemetry Stack ---")

    telemetry_script = project_root / "scripts" / "install-telemetry.py"
    if not telemetry_script.exists():
        print("  Telemetry installation script not found, skipping telemetry setup")
        return False

    print(
        "  This will install OpenTelemetry Collector and Prometheus for monitoring SysManage performance."
    )
    install_telemetry = input("  Install telemetry stack? (y/n): ").strip().lower()

    if install_telemetry not in ("y", "yes"):
        print("  Skipping telemetry stack installation")
        return False

    try:
        print("  Running telemetry installation script...")
        # Run the telemetry installation script with elevated privileges
        result = subprocess.run(
            [sys.executable, str(telemetry_script)],
            timeout=300,
            capture_output=False,
            check=False,
        )

        if result.returncode == 0:
            print("  ✅ Telemetry stack installed successfully!")
            return True
        else:
            print("  ❌ Telemetry stack installation failed")
            return False

    except subprocess.TimeoutExpired:
        print("  ❌ Telemetry installation timed out")
        return False
    except Exception as e:
        print(f"  ❌ Error installing telemetry stack: {e}")
        return False


def _start_vault_server(vault_cmd, vault_config_abs_path, log_file):
    """Launch ``bao server`` detached, logging to ``log_file``; the Popen."""
    # Start vault server with platform-specific handling.
    # vault_cmd is validated by is_safe_vault_path() in find_vault_binary().
    # Open the log file via ``with`` and let Popen dup the descriptor;
    # after Popen returns we can safely close the parent-side handle --
    # the child already has its own copy.  Without the ``with``, CodeQL
    # flags ``py/file-not-closed`` on the leaked fp.
    with open(log_file, "w", encoding="utf-8") as log_fp:
        if platform.system() == "Windows":
            # On Windows, use CREATE_NEW_PROCESS_GROUP to properly detach
            return subprocess.Popen(
                # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                [vault_cmd, "server", f"-config={vault_config_abs_path}"],
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                cwd=str(project_root),
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        return subprocess.Popen(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [vault_cmd, "server", f"-config={vault_config_abs_path}"],
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            cwd=str(project_root),
        )


def _check_vault_status(vault_cmd, env):
    """Report ``bao status``; never fatal."""
    print("  Verifying vault server is running...")
    try:
        status_result = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [vault_cmd, "status"],
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        print(f"  Vault status check: {status_result.returncode}")
        if "storage type" in status_result.stdout.lower():
            print("  Vault is using correct storage configuration")
    except Exception as e:
        print(f"  Warning: Could not verify vault status: {e}")


def _report_vault_init_failure(result):
    """Explain a failed ``operator init`` (already-initialized or otherwise)."""
    # If vault is already initialized, check if credentials exist
    if "already initialized" not in result.stderr.lower():
        print("  Vault initialization failed for another reason")
        return
    print("  Vault already initialized")
    credentials_file = project_root / ".vault_credentials"
    if credentials_file.exists():
        print("  Vault credentials file exists, fixing ownership...")
        fix_file_ownership(credentials_file)
        pid_file = project_root / ".openbao.pid"
        if pid_file.exists():
            fix_file_ownership(pid_file)
        return
    print("  ERROR: Vault is initialized but credentials file is missing!")
    print(
        "  This means the vault was previously initialized but the credentials were not saved."
    )
    print("  You need to either:")
    print("    1. Delete the vault data directory and re-run: rm -rf data/openbao")
    print("    2. Or manually unseal the vault if you have the credentials")


def _save_vault_credentials(unseal_key, root_token, pid):
    """Write .vault_credentials (0600) and .openbao.pid; the credentials path."""
    # Save credentials
    credentials_file = project_root / ".vault_credentials"
    print("  Saving vault credentials...")
    with open(credentials_file, "w", encoding="utf-8") as f:
        f.write("# OpenBAO Vault Credentials - KEEP SECURE\n")
        f.write("# Generated during vault initialization\n")
        f.write(f"UNSEAL_KEY={unseal_key}\n")
        f.write(f"ROOT_TOKEN={root_token}\n")

    # Set restrictive permissions on credentials file
    os.chmod(credentials_file, 0o600)

    # Fix ownership back to original user (if running under sudo)
    fix_file_ownership(credentials_file)

    # Save PID file
    pid_file = project_root / ".openbao.pid"
    with open(pid_file, "w", encoding="utf-8") as f:
        f.write(str(pid))

    # Fix ownership of PID file too
    fix_file_ownership(pid_file)
    return credentials_file


def initialize_vault():
    """Initialize OpenBAO vault with production configuration."""
    print("\n--- Initializing OpenBAO Vault ---")

    vault_cmd = find_vault_binary()
    if not vault_cmd:
        print("  OpenBAO/Vault not found, skipping vault initialization")
        print("  You can install OpenBAO later with: make install-dev")
        return None

    print(f"  Using vault binary: {vault_cmd}")

    # Clean up any stale vault data from previous failed attempts
    data_dir = project_root / "data" / "openbao"
    if data_dir.exists() and any(data_dir.iterdir()):
        print("  Cleaning up stale vault data from previous installation...")
        import shutil

        shutil.rmtree(data_dir, ignore_errors=True)
        data_dir.mkdir(parents=True, exist_ok=True)

    # Create production configuration
    vault_config_path = project_root / "openbao.hcl"
    vault_config = """storage "file" {
  path = "./data/openbao"
}

listener "tcp" {
  address     = "127.0.0.1:8200"
  tls_disable = true
}

api_addr = "http://127.0.0.1:8200"
cluster_addr = "https://127.0.0.1:8201"
ui = true
"""

    print("  Creating OpenBAO configuration file...")
    with open(vault_config_path, "w", encoding="utf-8") as f:
        f.write(vault_config)

    # Create data directory
    data_dir = project_root / "data" / "openbao"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Fix ownership of data directory (if running under sudo)
    fix_file_ownership(data_dir)

    # Start vault server
    print("  Starting OpenBAO server...")
    log_file = project_root / "logs" / "openbao.log"
    log_file.parent.mkdir(exist_ok=True)

    # Fix ownership of logs directory (if running under sudo)
    fix_file_ownership(log_file.parent)

    # Use absolute path for config file
    vault_config_abs_path = str(vault_config_path.absolute())

    vault_process = _start_vault_server(vault_cmd, vault_config_abs_path, log_file)

    # Fix ownership of the log file after it's created
    fix_file_ownership(log_file)

    # Wait for server to start (longer on Windows)
    if platform.system() == "Windows":
        time.sleep(8)
    else:
        time.sleep(5)

    # Set vault address
    env = os.environ.copy()
    env["BAO_ADDR"] = "http://127.0.0.1:8200"

    # Verify the vault server is actually running and responding
    _check_vault_status(vault_cmd, env)

    try:
        # Initialize vault
        print("  Initializing vault...")
        print(
            f"  DEBUG: Running command: {vault_cmd} operator init -key-shares=1 -key-threshold=1 -format=json"
        )
        print(f"  DEBUG: BAO_ADDR={env.get('BAO_ADDR')}")
        result = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [
                vault_cmd,
                "operator",
                "init",
                "-key-shares=1",
                "-key-threshold=1",
                "-format=json",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        print(f"  DEBUG: Init result return code: {result.returncode}")
        print(
            f"  DEBUG: Init result stdout: {result.stdout[:200] if result.stdout else 'None'}"
        )
        print(
            f"  DEBUG: Init result stderr: {result.stderr[:200] if result.stderr else 'None'}"
        )

        if result.returncode != 0:
            print(f"  Error initializing vault (return code {result.returncode})")
            print(f"  STDERR: {result.stderr}")
            print(f"  STDOUT: {result.stdout}")
            _report_vault_init_failure(result)
            vault_process.terminate()
            return None

        import json

        init_data = json.loads(result.stdout)
        unseal_key = init_data["unseal_keys_b64"][0]
        root_token = init_data["root_token"]

        # Unseal vault
        print("  Unsealing vault...")
        result = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [vault_cmd, "operator", "unseal", unseal_key],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        if result.returncode != 0:
            print(f"  Error unsealing vault: {result.stderr}")
            vault_process.terminate()
            return None

        # Set root token
        env["BAO_TOKEN"] = root_token

        # Enable KV v2 secrets engine
        print("  Enabling KV v2 secrets engine...")
        result = subprocess.run(
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            [vault_cmd, "secrets", "enable", "-version=2", "-path=secret", "kv"],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        if result.returncode != 0:
            print(f"  Warning: Could not enable KV v2 secrets engine: {result.stderr}")

        credentials_file = _save_vault_credentials(
            unseal_key, root_token, vault_process.pid
        )

        print("  OpenBAO vault initialized successfully!")
        # Never printed: install output ends up in terminals' scrollback and
        # CI logs (ROADMAP 28.5).  The root token is in the 0600 file.
        print(f"    Root token and unseal key saved to: {credentials_file}")

        return unseal_key, root_token

    except Exception as e:
        print(f"  Error during vault initialization: {e}")
        vault_process.terminate()
        return None


def server_token(root_token):
    """The server's least-privilege OpenBAO token (ROADMAP 28.5), made with the
    root token and remembered as APP_TOKEN in .vault_credentials; the root
    token itself only when OpenBAO refused, said plainly."""
    from scripts.openbao_init_unseal import ensure_app_token  # noqa: PLC0415

    token = ensure_app_token("http://127.0.0.1:8200", root_token)
    if not token:
        print("  WARNING: the server gets the OpenBAO ROOT token (see above).")
        return root_token
    credentials_file = project_root / ".vault_credentials"
    with contextlib.suppress(OSError):
        with open(credentials_file, "a", encoding="utf-8") as handle:
            handle.write(f"APP_TOKEN={token}\n")
    return token


def update_config_with_vault(config_path, unseal_key=None, root_token=None):
    """Update configuration file with vault settings.

    The unseal key is NOT written here: it stays in the 0600
    .vault_credentials file that start-openbao reads.  The config is read by
    the service and copied around (backups included), so a key in it would
    open OpenBAO for anyone holding a copy (ROADMAP 25.9).
    """
    if not unseal_key or not root_token:
        return

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        # Update vault configuration
        if "vault" not in config:
            config["vault"] = {}

        config["vault"].update(
            {
                "enabled": True,
                "url": "http://localhost:8200",
                "token": server_token(root_token),
                "mount_path": "secret",
                "timeout": 30,
                # Verified whenever the URL is https (28.4): writing False here
                # left the OpenBAO token unprotected the day someone moved
                # OpenBAO behind TLS.  Over http it has no effect.
                "verify_ssl": True,
                "dev_mode": False,  # Always use production mode
                "server": {
                    "enabled": True,
                    "config_file": "./openbao.hcl",
                    "data_path": "./data/openbao",
                    "initialized": True,
                },
            }
        )
        # An older run wrote the key into the config; take it out.
        config["vault"]["server"].pop("unseal_keys", None)

        # Write updated config
        with open(config_path, "w", encoding="utf-8") as f:
            yaml.dump(config, f, default_flow_style=False, sort_keys=False)

        print("  Configuration updated with vault settings.")

    except Exception as e:
        print(f"  Warning: Could not update config with vault settings: {e}")


def update_config_with_deployment_mode(
    config_path, deployment_mode, self_service_provisioning
):
    """Write the multi-tenancy block for the chosen deployment mode (Phase 13.1.G).

    Homelab/on-prem → ``multitenancy.enabled: false`` (the pre-13.1 behavior: one
    implicit tenant). SaaS → ``enabled: true`` plus the self-service flag. The
    control-plane registry uses the existing ``database`` block (config falls back
    ``registry`` → ``database``), so no separate registry credentials are written
    here; tenant database placements live in the registry, never in this YAML.
    """
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        if deployment_mode == "saas":
            config["multitenancy"] = {
                "enabled": True,
                "self_service_provisioning": bool(self_service_provisioning),
            }
        else:
            # Explicit false keeps the single-tenant default visible/auditable.
            config["multitenancy"] = {"enabled": False}

        with open(config_path, "w", encoding="utf-8") as f:
            yaml.dump(config, f, default_flow_style=False, sort_keys=False)

        label = (
            "SaaS / multi-tenant"
            if deployment_mode == "saas"
            else "homelab / single-tenant"
        )
        print(f"  Configuration updated for {label} deployment.")

    except Exception as e:
        print(f"  Warning: Could not update config with deployment mode: {e}")


def move_unseal_keys_out_of_config(config_path):
    """Take OpenBAO unseal keys out of the config (ROADMAP 25.9).

    Older runs wrote ``vault.server.unseal_keys`` into the config.  Nothing
    reads them there -- start-openbao unseals from .vault_credentials -- but a
    copy of the config (a backup, a support bundle) would carry the key.
    Keep the key in .vault_credentials (0600) first, then drop it from the
    config.
    """
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
    except OSError as e:
        print(f"  Warning: could not read {config_path}: {e}")
        return False
    server = (config.get("vault") or {}).get("server") or {}
    keys = server.get("unseal_keys")
    if not keys:
        return False

    print("\n--- Moving the OpenBAO unseal key out of the config ---")
    vault_creds_file = project_root / ".vault_credentials"
    existing = (
        vault_creds_file.read_text(encoding="utf-8")
        if vault_creds_file.exists()
        else ""
    )
    if "UNSEAL_KEY=" not in existing:
        fd = os.open(vault_creds_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            if not existing:
                f.write("# OpenBAO Vault Credentials - KEEP SECURE\n")
            f.write(f"UNSEAL_KEY={keys[0]}\n")
        os.chmod(vault_creds_file, 0o600)
        fix_file_ownership(vault_creds_file)
        print(f"  Unseal key kept in {vault_creds_file} (0600)")

    server.pop("unseal_keys", None)
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.dump(config, f, default_flow_style=False, sort_keys=False)
    print(f"  Removed vault.server.unseal_keys from {config_path}")
    return True


def fix_existing_vault_config(config_path):
    """Fix existing vault configuration to use production mode and proper token."""
    print("\n--- Updating Existing Vault Configuration ---")

    try:
        # Check if .vault_credentials exists
        vault_creds_file = project_root / ".vault_credentials"
        if not vault_creds_file.exists():
            print("  No vault credentials found, skipping vault config update")
            return

        # Read credentials
        vault_env = {}
        with open(vault_creds_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    vault_env[key] = value

        root_token = vault_env.get("ROOT_TOKEN")
        if not root_token:
            print("  No ROOT_TOKEN found in credentials, skipping vault config update")
            return
        app_token = vault_env.get("APP_TOKEN") or server_token(root_token)

        # Update config file
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}

        if "vault" in config:
            # Update existing vault configuration to production mode
            config["vault"]["dev_mode"] = False
            config["vault"]["token"] = app_token
            print("  Updated vault configuration:")
            print("    - dev_mode: false")
            print(
                "    - token: "
                + ("least-privilege" if app_token != root_token else "ROOT")
            )

            # Write updated config
            with open(config_path, "w", encoding="utf-8") as f:
                yaml.dump(config, f, default_flow_style=False, sort_keys=False)

            print("  Vault configuration updated to production mode")
        else:
            print("  No vault configuration found in config file")

    except Exception as e:
        print(f"  Error updating vault configuration: {e}")


def create_admin_user(user_data, salt):
    """Create the initial admin user in the database with all security roles."""
    print("\n--- Creating admin user ---")

    try:
        # Hash the password (salt is handled internally by argon2)
        ph = PasswordHasher()
        hashed_password = ph.hash(user_data["password"])

        # Create database session
        db = SessionLocal()()

        try:
            # Create the admin user
            admin_user = models.User(
                userid=user_data["email"],
                hashed_password=hashed_password,
                first_name=user_data["first_name"],
                last_name=user_data["last_name"],
                active=True,
                is_admin=True,
                is_locked=False,
                failed_login_attempts=0,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
            )

            db.add(admin_user)
            db.flush()  # Flush to get the admin_user.id

            print("  Admin user created successfully.")

            # Get all security roles
            all_roles = db.query(models.SecurityRole).all()
            if all_roles:
                print(
                    f"  Assigning all {len(all_roles)} security roles to admin user..."
                )

                # Create UserSecurityRole entries for each role
                for role in all_roles:
                    user_role = models.UserSecurityRole(
                        user_id=admin_user.id,
                        role_id=role.id,
                        granted_by=admin_user.id,  # Self-granted
                        granted_at=datetime.now(timezone.utc),
                    )
                    db.add(user_role)

                print("  All security roles assigned to admin user.")
            else:
                print("  Warning: No security roles found in database.")

            db.commit()

        finally:
            db.close()

    except Exception as e:
        print(f"Error creating admin user: {e}")
        sys.exit(1)


def _stop_sysmanage_server():
    """Stop a running SysManage server so it releases its database locks."""
    print("\n--- Stopping SysManage Server ---")
    try:
        make_cmd = get_make_command()
        result = subprocess.run(
            [make_cmd, "stop"],
            cwd=project_root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode == 0:
            print("  SysManage server stopped successfully")
        else:
            print(f"  Warning: Could not stop server: {result.stderr}")
            print("  Continuing anyway - database operations may be slower")
    except Exception as e:
        print(f"  Warning: Could not stop server: {e}")
        print("  Continuing anyway - database operations may be slower")


def _prime_openbao_secrets(config, salt, jwt_secret):
    """Best-effort: copy the generated secrets into OpenBAO."""
    try:
        from backend.config import secrets_service as _secrets_service

        _secret_bag = {"jwt_secret": jwt_secret, "password_salt": salt}
        # Phase 13.1.H: also prime the DB password and any optional secret
        # config (license key, MaxMind key) so the reclassified getters read
        # them from OpenBAO rather than YAML.  Only primed when actually set.
        _db_block = config.get("registry") or config.get("database") or {}
        for _name, _value in (
            ("db_password", _db_block.get("password")),
            # Recovery-account password (B-bucket): config.get_admin_password()
            # reads it from OpenBAO, YAML fallback during migration.
            (
                "admin_password",
                (config.get("security") or {}).get("admin_password"),
            ),
            ("license_key", (config.get("license") or {}).get("key")),
            (
                "maxmind_license_key",
                (config.get("geo_lookup") or {}).get("maxmind_license_key"),
            ),
        ):
            if _value:
                _secret_bag[_name] = _value
        if _secrets_service.store_config_secrets(_secret_bag):
            print(
                f"  Primed {len(_secret_bag)} secret(s) into OpenBAO "
                "(jwt_secret, password_salt, …)"
            )
    except Exception as _prime_exc:  # noqa: BLE001
        print(
            f"  Note: could not prime OpenBAO secrets ({_prime_exc}); "
            "YAML fallback remains in effect"
        )


def _fix_created_file_ownership():
    """Give the files this run created back to the invoking user."""
    print("\n--- Fixing file ownership ---")
    files_to_fix = [
        project_root / ".vault_credentials",
        project_root / ".openbao.pid",
        project_root / "logs",
        project_root / "logs" / "openbao.log",
        project_root / "openbao.hcl",
        project_root / "data",
        project_root / "data" / "openbao",
    ]

    for file_path in files_to_fix:
        if file_path.exists():
            fix_file_ownership(file_path)


def main():
    """Main installation routine."""
    try:
        # Note: Privilege elevation is handled by the wrapper script
        # check_elevated_privileges() - removed, wrapper handles this

        # Get user input
        user_data = get_user_input()

        # Check and fix database password BEFORE running install-dev
        # (install-dev runs migrations which need a working database connection)
        check_database_connectivity()

        # IMPORTANT: Reload config module to pick up the new database password
        # The config module caches the config at import time, so we need to reload it
        import importlib
        import backend.config.config
        import backend.persistence.db

        importlib.reload(backend.config.config)
        importlib.reload(backend.persistence.db)
        from backend.config.config import get_config

        # Install development dependencies (includes migrations)
        run_make_install_dev()

        # Generate new security keys
        salt, jwt_secret = generate_security_keys()

        # Update configuration file with new keys
        update_config_file(salt, jwt_secret)

        # Reload config AGAIN after updating security keys
        importlib.reload(backend.config.config)
        importlib.reload(backend.persistence.db)
        from backend.config.config import get_config

        # Load current configuration (after potential database config updates)
        config = get_config()
        if not config:
            print("Error: Could not load configuration.")
            sys.exit(1)

        # Stop SysManage server to release database locks
        _stop_sysmanage_server()

        # Drop all existing tables first
        drop_all_tables(config)

        # Run database migrations to rebuild schema
        run_database_migrations()

        # Fix existing vault configuration if present (updates dev_mode and token)
        config_path = get_config_file_path()
        if config_path:
            move_unseal_keys_out_of_config(config_path)
            fix_existing_vault_config(config_path)
            # Phase 13.1.G: persist the chosen deployment mode (multi-tenancy block).
            update_config_with_deployment_mode(
                config_path,
                user_data.get("deployment_mode", "homelab"),
                user_data.get("self_service_provisioning", False),
            )

        # Initialize OpenBAO vault (for fresh installations)
        vault_result = initialize_vault()
        if vault_result:
            unseal_key, root_token = vault_result
            if config_path:
                update_config_with_vault(config_path, unseal_key, root_token)

        # Install telemetry stack (optional)
        install_telemetry_stack()

        # Reload configuration to ensure we're using the updated salt
        config = get_config()
        if not config:
            print("Error: Could not reload configuration after update.")
            sys.exit(1)

        # Create admin user with new salt
        create_admin_user(user_data, salt)

        # Phase 13.1.H (config classification): prime OpenBAO with the
        # generated secrets so they become the source of truth -- the app's
        # startup overlay then reads them from OpenBAO instead of YAML.
        # Best-effort: if vault isn't reachable the YAML values still work via
        # the fallback.  (At this point the vault root token is in config, set
        # by update_config_with_vault above, so the write authenticates.)
        _prime_openbao_secrets(config, salt, jwt_secret)

        # Fix ownership of all created files (important for macOS/Linux when running under sudo)
        _fix_created_file_ownership()

        print("\n" + "=" * 60)
        print("Installation completed successfully!")
        print("=" * 60)
        print("\nYou can now log in with the credentials you provided")
        print("\nStart the SysManage server with: make start")
        print("Access the web interface at: http://localhost:3000")

    except KeyboardInterrupt:
        print("\n\nInstallation cancelled by user.")
        sys.exit(1)
    except Exception as e:
        print(f"\nUnexpected error: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
