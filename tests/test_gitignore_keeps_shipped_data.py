# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Shipped data files must not be hidden by .gitignore.

A bare ``data/`` rule matched every data directory in the tree and kept
backend/security/data/pq_certificate_vendors.yaml out of the repository,
so CI failed with FileNotFoundError (2026-12-14).
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_no_unanchored_data_rule():
    rules = [line.strip() for line in (ROOT / ".gitignore").read_text().splitlines()]
    assert (
        "data/" not in rules and "data" not in rules
    ), "anchor it as /data/ so backend/**/data stays in the repository"


def test_the_shipped_data_files_exist():
    for rel in (
        "backend/security/data/pq_certificate_vendors.yaml",
        "backend/data/oui.tsv.gz",
    ):
        assert (ROOT / rel).is_file(), rel
