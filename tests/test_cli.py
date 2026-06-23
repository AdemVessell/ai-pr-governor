from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class CliTests(unittest.TestCase):
    def test_json_not_git_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(__file__).resolve().parents[1]
            env = {"PYTHONPATH": str(root / "src")}
            proc = subprocess.run(
                [sys.executable, "-m", "ai_pr_governor", "open-pr", "--repo", tmp, "--json"],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["decision"], "block_tool")
        self.assertEqual(payload["findings"][0]["code"], "not_git_repo")

    def test_queue_json_without_github_repo_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(__file__).resolve().parents[1]
            env = {"PYTHONPATH": str(root / "src")}
            proc = subprocess.run(
                [sys.executable, "-m", "ai_pr_governor", "queue-status", "--repo", tmp, "--json"],
                cwd=root,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["decision"], "block_tool")
        self.assertTrue(payload["global_findings"])


if __name__ == "__main__":
    unittest.main()
