from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sync_upstream


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_repo(tmp: Path) -> None:
    _git(tmp, "init", "-b", "main")
    _git(tmp, "config", "user.email", "test@example.com")
    _git(tmp, "config", "user.name", "Test")
    (tmp / "src").mkdir()
    (tmp / "src" / "parser.py").write_text("PARSER = 'pdf-oxide'\n", encoding="utf-8")
    (tmp / "pyproject.toml").write_text('dependencies = ["pdf-oxide>=0.3.70"]\n', encoding="utf-8")
    _git(tmp, "add", ".")
    _git(tmp, "commit", "-m", "init")
    _git(tmp, "switch", "-c", "fork")
    (tmp / "fork_note.txt").write_text("fork change\n", encoding="utf-8")
    _git(tmp, "add", ".")
    _git(tmp, "commit", "-m", "fork commit")


class TestSyncUpstream(unittest.TestCase):
    def test_clean_sync_creates_staging_branch_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_repo(repo)
            _git(repo, "switch", "main")
            (repo / "upstream_feature.txt").write_text("new feature\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "upstream feature")
            _git(repo, "switch", "fork")

            code, msg = sync_upstream.sync_upstream(
                repo, base_branch="fork", upstream_ref="main", fetch=False, run_tests=False
            )
            self.assertEqual(code, 0, msg)
            self.assertIn("OK: clean sync ready", msg)

    def test_conflict_aborts_cleanly_and_leaves_tree_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_repo(repo)
            _git(repo, "switch", "main")
            (repo / "src" / "parser.py").write_text("PARSER = 'upstream-conflict'\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "upstream conflict")
            _git(repo, "switch", "fork")
            (repo / "src" / "parser.py").write_text("PARSER = 'fork-conflict'\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "fork conflict")

            code, msg = sync_upstream.sync_upstream(
                repo, base_branch="fork", upstream_ref="main", fetch=False, run_tests=False
            )
            self.assertEqual(code, 1)
            self.assertIn("merge conflict", msg)
            status = subprocess.run(
                ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
            ).stdout.strip()
            self.assertEqual(status, "")

    def test_reintroduced_pymupdf_fails_safe(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            _init_repo(repo)
            _git(repo, "switch", "main")
            (repo / "src" / "bad.py").write_text("import fitz\n", encoding="utf-8")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", "reintroduce fitz")
            _git(repo, "switch", "fork")

            code, msg = sync_upstream.sync_upstream(
                repo, base_branch="fork", upstream_ref="main", fetch=False, run_tests=False
            )
            self.assertEqual(code, 1)
            self.assertIn("pymupdf/fitz", msg)


if __name__ == "__main__":
    unittest.main()
