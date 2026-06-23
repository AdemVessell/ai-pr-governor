from __future__ import annotations

import unittest

from ai_pr_governor.models import GitEvidence, PullRequestEvidence
from ai_pr_governor.rules import evaluate


class RuleTests(unittest.TestCase):
    def base_evidence(self) -> GitEvidence:
        return GitEvidence(
            repo_path="/tmp/repo",
            in_git_repo=True,
            branch="feature/x",
            main_ref="origin/main",
            head_sha="abc",
            base_sha="base",
            merge_base_sha="base",
            ahead=1,
            behind=0,
            dirty=False,
            changed_files=["app.py"],
            pr=PullRequestEvidence(raw_error="not checked"),
        )

    def test_open_pr_allows_small_clean_branch(self) -> None:
        evidence = self.base_evidence()
        verdict = evaluate("open-pr", evidence)
        self.assertEqual(verdict.decision, "allow_tool")

    def test_open_pr_blocks_no_delta(self) -> None:
        evidence = self.base_evidence()
        evidence.ahead = 0
        verdict = evaluate("open-pr", evidence)
        self.assertEqual(verdict.decision, "block_tool")
        self.assertIn("no_branch_delta", {item.code for item in verdict.findings})

    def test_dirty_worktree_holds(self) -> None:
        evidence = self.base_evidence()
        evidence.dirty = True
        evidence.unstaged_files = ["app.py"]
        verdict = evaluate("open-pr", evidence)
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertIn("dirty_worktree", {item.code for item in verdict.findings})

    def test_conflict_markers_block(self) -> None:
        evidence = self.base_evidence()
        evidence.conflict_marker_files = ["app.py"]
        verdict = evaluate("open-pr", evidence)
        self.assertEqual(verdict.decision, "block_tool")
        self.assertIn("conflict_markers_present", {item.code for item in verdict.findings})

    def test_merge_blocks_failing_ci(self) -> None:
        evidence = self.base_evidence()
        evidence.pr = PullRequestEvidence(
            available=True,
            number=1,
            url="https://example.invalid/pr/1",
            head_sha="abc",
            merge_state_status="CLEAN",
            failing_checks=["tests"],
        )
        verdict = evaluate("merge-pr", evidence)
        self.assertEqual(verdict.decision, "block_tool")
        self.assertIn("ci_failing", {item.code for item in verdict.findings})

    def test_merge_holds_pending_ci(self) -> None:
        evidence = self.base_evidence()
        evidence.pr = PullRequestEvidence(
            available=True,
            number=1,
            url="https://example.invalid/pr/1",
            head_sha="abc",
            merge_state_status="CLEAN",
            pending_checks=["tests"],
        )
        verdict = evaluate("merge-pr", evidence)
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertIn("ci_pending", {item.code for item in verdict.findings})

    def test_merge_holds_unknown_mergeability(self) -> None:
        evidence = self.base_evidence()
        evidence.pr = PullRequestEvidence(
            available=True,
            number=1,
            url="https://example.invalid/pr/1",
            head_sha="abc",
            merge_state_status="UNKNOWN",
            passing_checks=["tests"],
        )
        verdict = evaluate("merge-pr", evidence)
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertIn("mergeability_unknown", {item.code for item in verdict.findings})

    def test_merge_blocks_dirty_merge_state(self) -> None:
        evidence = self.base_evidence()
        evidence.pr = PullRequestEvidence(
            available=True,
            number=1,
            url="https://example.invalid/pr/1",
            head_sha="abc",
            merge_state_status="DIRTY",
            passing_checks=["tests"],
        )
        verdict = evaluate("merge-pr", evidence)
        self.assertEqual(verdict.decision, "block_tool")
        self.assertIn("merge_conflict", {item.code for item in verdict.findings})


if __name__ == "__main__":
    unittest.main()
