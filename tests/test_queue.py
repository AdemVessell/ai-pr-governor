from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai_pr_governor.models import QueuePullRequest
from ai_pr_governor.queue import analyze_queue, build_land_plan, build_merge_waves, load_queue_snapshot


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

    def test_analyze_queue_is_idempotent_for_reused_pr_objects(self) -> None:
        prs = [pr(1, files=["shared.py"]), pr(2, files=["shared.py", "other.py"])]
        first = analyze_queue(prs)
        second = analyze_queue(prs)
        self.assertEqual(first.prs[1].overlaps_with, [1])
        self.assertEqual(second.prs[1].overlaps_with, [1])
        self.assertEqual([item.code for item in second.prs[1].findings], ["file_overlap_with_earlier_pr"])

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

    def test_land_plan_groups_multiple_ready_prs_into_wave(self) -> None:
        verdict = analyze_queue(
            [
                pr(1, files=["a.py"]),
                pr(2, files=["b.py"]),
                pr(3, files=["c.py"]),
                pr(4, files=["a.py", "later.py"]),
            ]
        )
        waves = build_merge_waves(verdict)
        self.assertEqual(waves[0]["prs"], [1, 2, 3])
        plan = build_land_plan(verdict)
        self.assertEqual(plan[0], "Wave 1: merge or enable auto-merge for PRs #1, #2, #3.")
        self.assertTrue(any("Hold PR #4: stack or rebase" in step for step in plan))

    def test_load_queue_snapshot_accepts_gh_pr_list_json(self) -> None:
        snapshot = [
            {
                "additions": 4,
                "baseRefName": "main",
                "changedFiles": 1,
                "createdAt": "2026-06-23T00:01:00Z",
                "deletions": 1,
                "files": [{"path": "a.py"}],
                "headRefName": "agent/a",
                "headRefOid": "abc123",
                "isDraft": False,
                "mergeStateStatus": "CLEAN",
                "number": 1,
                "reviewDecision": "",
                "statusCheckRollup": [{"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"}],
                "title": "A",
                "updatedAt": "2026-06-23T00:01:00Z",
                "url": "https://example.test/pr/1",
            }
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            prs, findings = load_queue_snapshot(path)
        self.assertFalse(findings)
        self.assertEqual(prs[0].number, 1)
        self.assertEqual(prs[0].files, ["a.py"])
        self.assertEqual(prs[0].passing_checks, ["tests"])

    def test_load_queue_snapshot_accepts_governor_json_without_reusing_old_findings(self) -> None:
        snapshot = {
            "prs": [
                {
                    "number": 1,
                    "title": "Fresh",
                    "created_at": "2026-06-23T00:01:00Z",
                    "merge_state_status": "CLEAN",
                    "changed_file_count": 1,
                    "files": ["fresh.py"],
                    "findings": [{"severity": "critical", "code": "old_result", "message": "stale"}],
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.json"
            path.write_text(json.dumps(snapshot), encoding="utf-8")
            prs, findings = load_queue_snapshot(path)
        self.assertFalse(findings)
        self.assertEqual(prs[0].findings, [])
        self.assertEqual(analyze_queue(prs).decision, "allow_tool")

    def test_high_volume_agent_queue_stress(self) -> None:
        prs = []
        for number in range(1, 161):
            prs.append(pr(number, files=[f"area/{number}.py"]))
        for number in range(161, 201):
            prs.append(pr(number, files=[f"area/{1 + (number - 161) % 20}.py", f"overlap/{number}.py"]))
        for number in range(201, 221):
            prs.append(pr(number, files=[f"pending/{number}.py"], pending=["tests"]))
        for number in range(221, 241):
            prs.append(pr(number, files=[f"failing/{number}.py"], failing=["tests"]))

        verdict = analyze_queue(prs)
        payload = verdict.to_dict()
        self.assertEqual(payload["counts"]["total"], 240)
        self.assertEqual(payload["counts"]["ready"], 160)
        self.assertEqual(payload["counts"]["held"], 60)
        self.assertEqual(payload["counts"]["blocked"], 20)
        waves = build_merge_waves(verdict)
        self.assertEqual(len(waves), 8)
        self.assertTrue(all(len(wave["prs"]) == 20 for wave in waves))
        uncapped = build_merge_waves(verdict, max_wave_size=0)
        self.assertEqual(len(uncapped), 1)
        self.assertEqual(len(uncapped[0]["prs"]), 160)


if __name__ == "__main__":
    unittest.main()
