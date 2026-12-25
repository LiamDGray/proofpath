#!/usr/bin/env python3
"""Fail-safe upstream sync helper for the pdf-oxide Proofpath fork.

Never touches `main` or the fork branch directly on conflict or regression:
1. Merges `upstream/main` into a temporary staging branch `sync/upstream-<ts>`.
2. On merge conflict: runs `git merge --abort`, restores original branch, deletes staging branch, exits 1.
3. Checks that zero `pymupdf` / `fitz` dependencies were reintroduced in `pyproject.toml` or `src/`.
4. Optionally runs `pytest` before declaring the staging branch ready to fast-forward.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

AGPL_PATTERNS = (
    re.compile(r"(?i)\bpymupdf\b"),
    re.compile(r"(?i)^\s*(import|from)\s+fitz\b", re.MULTILINE),
)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
    )


def find_agpl_leaks(repo: Path) -> list[str]:
    """Return relative file paths in pyproject.toml or src/ referencing pymupdf/fitz."""
    leaks: list[str] = []
    targets: list[Path] = []
    pyproject = repo / "pyproject.toml"
    if pyproject.is_file():
        targets.append(pyproject)
    src_dir = repo / "src"
    if src_dir.is_dir():
        targets.extend(sorted(src_dir.rglob("*.py")))

    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(pat.search(text) for pat in AGPL_PATTERNS):
            leaks.append(str(path.relative_to(repo)))
    return leaks


def sync_upstream(
    repo: Path,
    base_branch: str = "feat/replace-agpl-pymupdf",
    upstream_ref: str = "upstream/main",
    fetch: bool = True,
    run_tests: bool = True,
    test_cmd: list[str] | None = None,
) -> tuple[int, str]:
    """Attempt a fail-safe merge of upstream_ref into a staging branch."""
    dirty = _git(repo, "status", "--porcelain").stdout.strip()
    if dirty:
        return 1, "FAIL-SAFE ABORT: working tree is not clean."

    orig_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    if fetch:
        f = _git(repo, "fetch", "upstream", "--prune", check=False)
        if f.returncode != 0:
            return 1, f"FAIL-SAFE ABORT: git fetch upstream failed: {f.stderr.strip()}"

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    staging = f"sync/upstream-{stamp}"
    _git(repo, "switch", "-c", staging, base_branch)

    merge = _git(repo, "merge", "--no-edit", upstream_ref, check=False)
    if merge.returncode != 0:
        conflicts = _git(repo, "diff", "--name-only", "--diff-filter=U", check=False).stdout.strip()
        _git(repo, "merge", "--abort", check=False)
        _git(repo, "switch", orig_branch, check=False)
        _git(repo, "branch", "-D", staging, check=False)
        return (
            1,
            f"FAIL-SAFE ABORT: merge conflict with {upstream_ref}; staging branch removed.\n"
            f"Conflicting files:\n{conflicts or '(see git merge output)'}",
        )

    leaks = find_agpl_leaks(repo)
    if leaks:
        _git(repo, "switch", orig_branch, check=False)
        _git(repo, "branch", "-D", staging, check=False)
        return (
            1,
            "FAIL-SAFE ABORT: upstream reintroduced AGPL pymupdf/fitz in: "
            + ", ".join(leaks),
        )

    if run_tests:
        cmd = test_cmd or [sys.executable, "-m", "pytest", "-q"]
        res = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            _git(repo, "switch", orig_branch, check=False)
            _git(repo, "branch", "-D", staging, check=False)
            tail = "\n".join((res.stdout + "\n" + res.stderr).splitlines()[-20:])
            return 1, f"FAIL-SAFE ABORT: tests failed after merge; staging branch removed.\n{tail}"

    return (
        0,
        f"OK: clean sync ready on branch '{staging}' (zero pymupdf/fitz leaks).\n"
        f"Review and land with:\n  git switch {base_branch} && git merge --ff-only {staging} && git branch -d {staging}",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="Path to proofpath repo")
    parser.add_argument("--base", default="feat/replace-agpl-pymupdf")
    parser.add_argument("--upstream-ref", default="upstream/main")
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--skip-tests", action="store_true")
    args = parser.parse_args(argv)
    code, msg = sync_upstream(
        Path(args.repo).resolve(),
        base_branch=args.base,
        upstream_ref=args.upstream_ref,
        fetch=not args.no_fetch,
        run_tests=not args.skip_tests,
    )
    print(msg)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
