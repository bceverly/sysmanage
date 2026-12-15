# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No test module is kept out of the repository by .gitignore.

.gitignore's secret-file pattern *unseal_key* matched
tests/test_unseal_keys_out_of_config.py, so the file was never committed: it
passed on every developer machine and was missing from CI's checkout, where
the s390x byte-order job, which names it, failed with "file or directory not
found" (v3.16.1.3).  This applies the root .gitignore's rules (the subset the
file uses: comments, negation, anchored and unanchored globs, directory-only
patterns, **) to every test module, without calling git.  It also checks
that each file the s390x job lists exists.
"""

import fnmatch
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "build-and-release.yml"


def _rules():
    rules = []
    for raw in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:] if negated else line
        dir_only = pattern.endswith("/")
        pattern = pattern.rstrip("/")
        anchored = "/" in pattern
        rules.append((negated, pattern.lstrip("/"), anchored, dir_only))
    return rules


def _glob(pattern, text):
    # fnmatch's * crosses "/", which over-matches only for anchored patterns
    # with a single *; .gitignore's ** is what this repository uses there.
    return fnmatch.fnmatchcase(text, pattern.replace("**/", "*").replace("**", "*"))


def _matches(rule, rel):
    _, pattern, anchored, dir_only = rule
    parts = rel.split("/")
    # A directory rule matches a parent directory; a file rule the file too.
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts) - 1)]
    if not dir_only:
        candidates.append(rel)
    for candidate in candidates:
        if anchored and _glob(pattern, candidate):
            return True
        if not anchored and _glob(pattern, candidate.rsplit("/", 1)[-1]):
            return True
    return False


def _ignored(rel, rules):
    ignored = False
    for rule in rules:
        if _matches(rule, rel):
            ignored = not rule[0]
    return ignored


def test_the_matcher_sees_the_pattern_that_hid_a_test():
    rules = [(False, "*unseal_key*", False, False)]
    assert _ignored("tests/test_unseal_keys_out_of_config.py", rules)
    assert not _ignored("tests/test_password_hash.py", rules)
    rules.append((True, "test_*.py", False, False))
    assert not _ignored("tests/test_unseal_keys_out_of_config.py", rules)
    assert _ignored("unseal_keys.json", rules)


def test_no_test_module_is_ignored():
    rules = _rules()
    hidden = sorted(
        path.relative_to(ROOT).as_posix()
        for top in ("tests", "backend/tests")
        if (ROOT / top).is_dir()
        for path in (ROOT / top).rglob("test_*.py")
        if "__pycache__" not in path.parts
        and _ignored(path.relative_to(ROOT).as_posix(), rules)
    )
    assert not hidden, (
        f".gitignore keeps these test modules out of the repository: {hidden}. "
        "Narrow the pattern that matches them, or add a negation after it."
    )


def test_every_file_the_s390x_job_lists_exists():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    job = workflow.split("\n  s390x-tests:", 1)[1].split("\n    steps:", 1)[0]
    listed = re.findall(r"tests/[\w/]+\.py", job)
    assert listed, "no test files found in the s390x-tests job's TESTS"
    missing = [name for name in listed if not (ROOT / name).is_file()]
    assert not missing, f"s390x-tests lists files that do not exist: {missing}"
    rules = _rules()
    hidden = [name for name in listed if _ignored(name, rules)]
    assert not hidden, f"s390x-tests lists files .gitignore keeps out: {hidden}"
