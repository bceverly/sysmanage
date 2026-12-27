#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Update requirements-prod.txt from requirements.txt

This script extracts production runtime dependencies from requirements.txt
and generates requirements-prod.txt, excluding development/testing dependencies.
"""

import re
import sys
from pathlib import Path

# Dev/test tools that should be excluded from production
# These are only needed for development, testing, linting, and security scanning
DEV_PACKAGES = {
    # Code quality and linting
    "black",
    "isort",
    "pylint",
    "astroid",
    "mccabe",
    "dill",
    "tomlkit",
    # Testing frameworks and tools
    "pytest",
    "pytest-asyncio",
    "pytest-cov",
    "pytest-xdist",
    "hypothesis",
    "sortedcontainers",
    "coverage",
    "iniconfig",
    "pluggy",
    # Security scanning tools (used in CI/CD, not at runtime)
    "bandit",
    "safety",
    "safety-schemas",
    "nltk",
    "semgrep",
    "pip-audit",
    # filelock: pip-audit's cache backend (cachecontrol[filecache])
    "filelock",
    # UI testing and browser automation (used in tests, not at runtime)
    "playwright",
    "selenium",
    "webdriver-manager",
    # .po parsing for the i18n tests and scripts; the server reads the
    # committed .mo catalogs with the standard gettext module
    "polib",
}


def _is_dev_section_marker(line: str) -> bool:
    """True for the line that starts the development dependencies section."""
    return "Development dependencies" in line or "development" in line.lower()


def _is_dev_package(line: str) -> bool:
    """True when the requirement on ``line`` names a dev/test-only package."""
    # Extract package name (before ==, >=, etc.)
    pkg_name = re.split(r"[<>=!]", line)[0].strip()
    return pkg_name in DEV_PACKAGES


def parse_requirements(requirements_file: Path) -> tuple[list[str], list[str]]:
    """
    Parse requirements.txt and separate production from development dependencies.

    Returns:
        tuple: (production_deps, dev_deps)
    """
    production_deps = []
    dev_deps = []
    in_dev_section = False

    with open(requirements_file, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip()

            # Skip empty lines in output collection
            if not line:
                continue

            # Check if we've hit the development dependencies section
            if _is_dev_section_marker(line):
                in_dev_section = True
                continue

            if line.startswith("#"):
                # Keep section comments for production; skip pure comment
                # lines in the dev section
                if not in_dev_section:
                    production_deps.append(line)
                continue

            # Add dependencies to appropriate list
            if in_dev_section or _is_dev_package(line):
                dev_deps.append(line)
            else:
                production_deps.append(line)

    return production_deps, dev_deps


def generate_requirements_prod(production_deps: list[str], output_file: Path):
    """Generate requirements-prod.txt with production dependencies only."""

    header = [
        "# Production runtime dependencies only",
        "# This file is AUTO-GENERATED from requirements.txt",
        "# DO NOT EDIT MANUALLY - run scripts/update-requirements-prod.py instead",
        "#",
        "# For development dependencies, see requirements.txt",
        "",
    ]

    with open(output_file, "w", encoding="utf-8") as f:
        # Write header
        for line in header:
            f.write(line + "\n")

        # Write production dependencies
        current_section = None
        for line in production_deps:
            # Track sections to add blank lines between them
            if line.startswith("#"):
                if current_section is not None:
                    f.write("\n")
                current_section = line

            f.write(line + "\n")

        # Ensure file ends with newline
        if not production_deps[-1].endswith("\n"):
            f.write("\n")


def main():
    # Get script directory and project root
    script_dir = Path(__file__).parent
    project_root = script_dir.parent

    requirements_file = project_root / "requirements.txt"
    requirements_prod_file = project_root / "requirements-prod.txt"

    # Check if requirements.txt exists
    if not requirements_file.exists():
        print(f"ERROR: {requirements_file} not found!")
        return 1

    print(f"Reading {requirements_file}...")
    production_deps, dev_deps = parse_requirements(requirements_file)

    print(f"Found {len(production_deps)} production dependencies")
    print(f"Found {len(dev_deps)} development dependencies")

    # Show what will be in production
    print("\nProduction dependencies:")
    for dep in production_deps:
        if not dep.startswith("#"):
            print(f"  - {dep}")

    print(f"\nGenerating {requirements_prod_file}...")
    generate_requirements_prod(production_deps, requirements_prod_file)

    print(f"[OK] Successfully generated {requirements_prod_file}")
    print("\nDevelopment dependencies excluded:")
    for dep in dev_deps:
        print(f"  - {dep}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
