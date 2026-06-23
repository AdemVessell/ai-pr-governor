from __future__ import annotations

import unittest

from ai_pr_governor.models import QueuePullRequest
from ai_pr_governor.queue import analyze_queue, build_land_plan


def pr(
    number: int,
    *,
    files: list[str] | None = None,
    failing: list[str] | None = None,
    pending: list[str] | None = None,
    draft: bool = False,
    merge_state: str = "CLEAN",
    changed_file_count: int | None = None,
) -> QueuePullRequest:
    return QueuePullRequest(
        number=number,
        title=f"PR {number}",
        created_at=f"2026-06-23T00:{number:02d}:00Z",
        is_draft=draft,
        merge_state_status=merge_state,
        changed_file_count=changed_file_count if changed_file_count is not None else len(files or []),
        files=files or [],
        failing_checks=failing or [],
        pending_checks=pending or [],
    )


class QueueTests(unittest.TestCase):
    def test_recommends_small_ready_pr(self) -> None:
        verdict = analyze_queue(
            [
                pr(1, files=["a.py", "b.py"]),
                pr(2, files=["c.py"]),
            ]
        )
        self.assertEqual(verdict.decision, "allow_tool")
        self.assertIsNotNone(verdict.recommended_next)
        self.assertEqual(verdict.recommended_next.number, 2)

    def test_failing_ci_blocks_pr(self) -> None:
        verdict = analyze_queue([pr(1, files=["a.py"], failing=["tests"])])
        self.assertEqual(verdict.decision, "block_tool")
        self.assertEqual(verdict.prs[0].decision, "block_tool")
        self.assertIn("ci_failing", {item.code for item in verdict.prs[0].findings})

    def test_pending_ci_holds_queue(self) -> None:
        verdict = analyze_queue([pr(1, files=["a.py"], pending=["tests"])])
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertEqual(verdict.prs[0].decision, "hold_for_reaudit")

    def test_unknown_mergeability_holds_pr(self) -> None:
        verdict = analyze_queue([pr(1, files=["a.py"], merge_state="UNKNOWN")])
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertEqual(verdict.prs[0].decision, "hold_for_reaudit")
        self.assertIn("mergeability_unknown", {item.code for item in verdict.prs[0].findings})

    def test_dirty_merge_state_reports_merge_conflict(self) -> None:
        verdict = analyze_queue([pr(1, files=["shared.py"], merge_state="DIRTY")])
        self.assertEqual(verdict.decision, "block_tool")
        self.assertEqual(verdict.prs[0].decision, "block_tool")
        self.assertIn("merge_conflict", {item.code for item in verdict.prs[0].findings})

    def test_file_overlap_holds_later_pr(self) -> None:
        verdict = analyze_queue(
            [
                pr(1, files=["shared.py"]),
                pr(2, files=["shared.py", "other.py"]),
            ]
        )
        self.assertEqual(verdict.prs[0].decision, "allow_tool")
        self.assertEqual(verdict.prs[1].decision, "hold_for_reaudit")
        self.assertEqual(verdict.prs[1].overlaps_with, [1])

    def test_no_open_prs_holds(self) -> None:
        verdict = analyze_queue([])
        self.assertEqual(verdict.decision, "hold_for_reaudit")
        self.assertEqual(verdict.summary, "No open PRs were found.")

    def test_land_plan_orders_ready_and_repairs(self) -> None:
        verdict = analyze_queue(
            [
                pr(1, files=["a.py"]),
                pr(2, files=["shared.py"], merge_state="DIRTY"),
                pr(3, files=["fail.py"], failing=["tests"]),
                pr(4, files=["draft.py"], draft=True),
            ]
        )
        plan = build_land_plan(verdict)
        self.assertIn("Merge or enable auto-merge for PR #1", plan[0])
        self.assertTrue(any("Block PR #2: rebase/restack" in step for step in plan))
        self.assertTrue(any("Block PR #3: fix failing CI" in step for step in plan))
        self.assertTrue(any("Hold PR #4: remove draft state" in step for step in plan))


if __name__ == "__main__":
    unittest.main()
