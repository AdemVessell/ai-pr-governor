from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import Finding, QueuePullRequest, QueueVerdict


PR_LIST_FIELDS = [
    "additions",
    "baseRefName",
    "changedFiles",
    "createdAt",
    "deletions",
    "files",
    "headRefName",
    "headRefOid",
    "isDraft",
    "mergeStateStatus",
    "number",
    "reviewDecision",
    "statusCheckRollup",
    "title",
    "updatedAt",
    "url",
]


def _run(args: list[str], cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _finding(severity: str, code: str, message: str, **evidence: object) -> Finding:
    return Finding(severity, code, message, evidence)  # type: ignore[arg-type]


def _classify_checks(checks: list[dict[str, Any]]) -> tuple[list[str], list[str], list[str]]:
    failing: list[str] = []
    pending: list[str] = []
    passing: list[str] = []
    for check in checks:
        name = str(check.get("name") or check.get("workflowName") or "unknown")
        conclusion = str(check.get("conclusion") or "").upper()
        status = str(check.get("status") or "").upper()
        if conclusion in {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED"}:
            failing.append(name)
        elif status and status != "COMPLETED":
            pending.append(name)
        elif conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"}:
            passing.append(name)
    return sorted(failing), sorted(pending), sorted(passing)


def _file_names(files: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for item in files:
        path = item.get("path") or item.get("filename")
        if path:
            names.append(str(path))
    return sorted(set(names))


def _pr_from_json(row: dict[str, Any]) -> QueuePullRequest:
    failing, pending, passing = _classify_checks(row.get("statusCheckRollup") or [])
    return QueuePullRequest(
        number=int(row.get("number") or 0),
        title=str(row.get("title") or ""),
        url=row.get("url"),
        base_ref=row.get("baseRefName"),
        head_ref=row.get("headRefName"),
        head_sha=row.get("headRefOid"),
        created_at=row.get("createdAt"),
        updated_at=row.get("updatedAt"),
        is_draft=bool(row.get("isDraft")),
        merge_state_status=row.get("mergeStateStatus"),
        review_decision=row.get("reviewDecision"),
        changed_file_count=int(row.get("changedFiles") or 0),
        additions=int(row.get("additions") or 0),
        deletions=int(row.get("deletions") or 0),
        files=_file_names(row.get("files") or []),
        failing_checks=failing,
        pending_checks=pending,
        passing_checks=passing,
    )


def collect_queue(repo: str | Path, *, limit: int = 50) -> tuple[list[QueuePullRequest], list[Finding]]:
    cwd = Path(repo).resolve()
    if not shutil.which("gh"):
        return [], [_finding("critical", "gh_missing", "GitHub CLI is required for queue inspection.")]

    args = [
        "gh",
        "pr",
        "list",
        "--state",
        "open",
        "--limit",
        str(limit),
        "--json",
        ",".join(PR_LIST_FIELDS),
    ]
    code, out, err = _run(args, cwd)
    if code != 0:
        return [], [_finding("critical", "gh_pr_list_failed", "Could not list open PRs.", error=err or out)]
    try:
        rows = json.loads(out)
    except json.JSONDecodeError as exc:
        return [], [_finding("critical", "gh_json_parse_failed", "Could not parse gh JSON output.", error=str(exc))]
    if not isinstance(rows, list):
        return [], [_finding("critical", "gh_json_shape_error", "gh returned a non-list PR payload.")]

    prs = [_pr_from_json(row) for row in rows]
    prs.sort(key=lambda item: (item.created_at or "", item.number))
    return prs, []


def analyze_queue(
    prs: list[QueuePullRequest],
    *,
    max_files: int = 12,
    require_review: bool = False,
) -> QueueVerdict:
    global_findings: list[Finding] = []
    if not prs:
        return QueueVerdict(
            decision="hold_for_reaudit",
            summary="No open PRs were found.",
            global_findings=[_finding("warning", "no_open_prs", "No open PRs are available to merge.")],
            required_next_steps=["Create a PR or point the governor at the correct repository."],
        )

    earlier_by_file: dict[str, int] = {}
    for pr in prs:
        if pr.is_draft:
            pr.findings.append(_finding("warning", "draft_pr", "PR is still draft."))
        status = (pr.merge_state_status or "UNKNOWN").upper()
        if status == "UNKNOWN":
            pr.findings.append(
                _finding(
                    "warning",
                    "mergeability_unknown",
                    "GitHub mergeability is unknown; refresh queue status before landing.",
                    merge_state_status=pr.merge_state_status,
                )
            )
        elif status == "DIRTY":
            pr.findings.append(
                _finding(
                    "critical",
                    "merge_conflict",
                    "This PR has merge conflicts after queue movement.",
                    merge_state_status=pr.merge_state_status,
                )
            )
        elif status not in {"CLEAN", "HAS_HOOKS"}:
            pr.findings.append(
                _finding(
                    "critical",
                    "not_mergeable",
                    "GitHub does not report this PR as cleanly mergeable.",
                    merge_state_status=pr.merge_state_status,
                )
            )
        if pr.failing_checks:
            pr.findings.append(_finding("critical", "ci_failing", "CI checks are failing.", checks=pr.failing_checks))
        if pr.pending_checks:
            pr.findings.append(_finding("warning", "ci_pending", "CI checks are still pending.", checks=pr.pending_checks))
        if require_review and pr.review_decision not in {"APPROVED"}:
            pr.findings.append(
                _finding(
                    "warning",
                    "review_not_approved",
                    "Review is required by policy but not approved.",
                    review_decision=pr.review_decision,
                )
            )
        if pr.changed_file_count > max_files:
            pr.findings.append(
                _finding(
                    "warning",
                    "large_pr",
                    "PR is large for high-velocity landing; consider stacking or batching.",
                    changed_file_count=pr.changed_file_count,
                    max_files=max_files,
                )
            )

        overlaps = sorted({earlier_by_file[path] for path in pr.files if path in earlier_by_file})
        if overlaps:
            pr.overlaps_with = overlaps
            pr.findings.append(
                _finding(
                    "warning",
                    "file_overlap_with_earlier_pr",
                    "This PR touches files already touched by an earlier open PR.",
                    overlaps_with=overlaps,
                )
            )
        for path in pr.files:
            earlier_by_file.setdefault(path, pr.number)

    ready = [item for item in prs if item.decision == "allow_tool"]
    held = [item for item in prs if item.decision == "hold_for_reaudit"]
    blocked = [item for item in prs if item.decision == "block_tool"]

    if ready:
        recommended = sorted(ready, key=lambda item: (item.changed_file_count, item.number))[0]
        decision = "allow_tool"
        summary = f"PR #{recommended.number} is the next safest merge candidate."
    elif blocked and not held:
        recommended = None
        decision = "block_tool"
        summary = "Every open PR is blocked by current evidence."
    else:
        recommended = None
        decision = "hold_for_reaudit"
        summary = "No PR is ready to merge; the queue needs repair or fresher evidence."

    steps: list[str] = []
    if ready:
        steps.append(f"Merge or auto-merge PR #{recommended.number}, then refresh queue status.")
    if held:
        steps.append("For held PRs: wait for CI, remove draft state, split large diffs, or stack overlapping changes.")
    if any(any(finding.code == "merge_conflict" for finding in item.findings) for item in prs):
        steps.append("For conflicted PRs: rebase onto current main or restack after the PR that changed the same files.")
    if blocked:
        steps.append("For blocked PRs: fix failing CI or merge conflicts before retrying.")
    if any(item.overlaps_with for item in prs):
        steps.append("Use stacked PRs or an integration branch for overlapping file sets.")

    return QueueVerdict(
        decision=decision,  # type: ignore[arg-type]
        summary=summary,
        prs=prs,
        recommended_next=recommended,
        global_findings=global_findings,
        required_next_steps=steps,
    )


def build_land_plan(verdict: QueueVerdict) -> list[str]:
    steps: list[str] = []
    ready = [item for item in verdict.prs if item.decision == "allow_tool"]
    held = [item for item in verdict.prs if item.decision == "hold_for_reaudit"]
    blocked = [item for item in verdict.prs if item.decision == "block_tool"]

    for pr in sorted(ready, key=lambda item: (item.changed_file_count, item.number)):
        steps.append(f"Merge or enable auto-merge for PR #{pr.number}: {pr.title}")

    for pr in held:
        codes = {finding.code for finding in pr.findings}
        if "draft_pr" in codes:
            steps.append(f"Hold PR #{pr.number}: remove draft state when ready.")
        elif "ci_pending" in codes:
            steps.append(f"Hold PR #{pr.number}: wait for CI to finish.")
        elif "mergeability_unknown" in codes:
            steps.append(f"Hold PR #{pr.number}: refresh GitHub mergeability before landing.")
        elif "file_overlap_with_earlier_pr" in codes:
            overlaps = ", ".join(f"#{num}" for num in pr.overlaps_with)
            steps.append(f"Hold PR #{pr.number}: stack or rebase after overlapping PR(s) {overlaps}.")
        elif "large_pr" in codes:
            steps.append(f"Hold PR #{pr.number}: split, stack, or batch the large diff.")
        else:
            steps.append(f"Hold PR #{pr.number}: refresh evidence before landing.")

    for pr in blocked:
        codes = {finding.code for finding in pr.findings}
        if "merge_conflict" in codes:
            steps.append(f"Block PR #{pr.number}: rebase/restack and resolve merge conflicts.")
        elif "ci_failing" in codes:
            steps.append(f"Block PR #{pr.number}: fix failing CI before merge.")
        elif "not_mergeable" in codes:
            steps.append(f"Block PR #{pr.number}: resolve GitHub mergeability blocker.")
        else:
            steps.append(f"Block PR #{pr.number}: current evidence does not warrant merge.")

    if not steps:
        steps.append("No PR work is currently actionable.")
    return steps


def inspect_queue(
    repo: str | Path,
    *,
    limit: int = 50,
    max_files: int = 12,
    require_review: bool = False,
) -> QueueVerdict:
    prs, findings = collect_queue(repo, limit=limit)
    if findings:
        return QueueVerdict(
            decision="block_tool",
            summary="PR queue could not be inspected.",
            global_findings=findings,
            required_next_steps=["Run inside a GitHub repository with authenticated gh CLI."],
        )
    return analyze_queue(prs, max_files=max_files, require_review=require_review)
