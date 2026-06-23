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


def _file_names(files: list[Any]) -> list[str]:
    names: list[str] = []
    for item in files:
        if isinstance(item, str):
            names.append(item)
            continue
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


def _pr_from_snapshot_json(row: dict[str, Any]) -> QueuePullRequest:
    if "statusCheckRollup" in row:
        return _pr_from_json(row)
    return QueuePullRequest(
        number=int(row.get("number") or 0),
        title=str(row.get("title") or ""),
        url=row.get("url"),
        base_ref=row.get("base_ref") or row.get("baseRefName"),
        head_ref=row.get("head_ref") or row.get("headRefName"),
        head_sha=row.get("head_sha") or row.get("headRefOid"),
        created_at=row.get("created_at") or row.get("createdAt"),
        updated_at=row.get("updated_at") or row.get("updatedAt"),
        is_draft=bool(row.get("is_draft") if "is_draft" in row else row.get("isDraft")),
        merge_state_status=row.get("merge_state_status") or row.get("mergeStateStatus"),
        review_decision=row.get("review_decision") or row.get("reviewDecision"),
        changed_file_count=int(row.get("changed_file_count") or row.get("changedFiles") or 0),
        additions=int(row.get("additions") or 0),
        deletions=int(row.get("deletions") or 0),
        files=_file_names(row.get("files") or []),
        failing_checks=[str(item) for item in row.get("failing_checks") or []],
        pending_checks=[str(item) for item in row.get("pending_checks") or []],
        passing_checks=[str(item) for item in row.get("passing_checks") or []],
    )


def load_queue_snapshot(snapshot_path: str | Path) -> tuple[list[QueuePullRequest], list[Finding]]:
    path = Path(snapshot_path).expanduser().resolve()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [], [_finding("critical", "snapshot_read_failed", "Could not read queue snapshot.", error=str(exc))]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        return [], [_finding("critical", "snapshot_json_parse_failed", "Could not parse queue snapshot JSON.", error=str(exc))]

    rows: object
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("prs") or payload.get("pull_requests") or payload.get("items")
    else:
        rows = None

    if not isinstance(rows, list):
        return [], [
            _finding(
                "critical",
                "snapshot_shape_error",
                "Queue snapshot must be a gh pr list JSON array or a governor JSON object with a prs list.",
            )
        ]

    prs: list[QueuePullRequest] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            return [], [
                _finding(
                    "critical",
                    "snapshot_row_shape_error",
                    "Queue snapshot row is not an object.",
                    row_index=index,
                )
            ]
        try:
            prs.append(_pr_from_snapshot_json(row))
        except (TypeError, ValueError) as exc:
            return [], [
                _finding(
                    "critical",
                    "snapshot_row_parse_failed",
                    "Could not parse queue snapshot row.",
                    row_index=index,
                    error=str(exc),
                )
            ]
    prs.sort(key=lambda item: (item.created_at or "", item.number))
    return prs, []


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


def build_merge_waves(verdict: QueueVerdict, *, max_wave_size: int = 20) -> list[dict[str, object]]:
    waves: list[dict[str, object]] = []
    ready = sorted(
        [item for item in verdict.prs if item.decision == "allow_tool"],
        key=lambda item: (item.changed_file_count, item.number),
    )
    current: list[QueuePullRequest] = []
    current_files: set[str] = set()
    wave_number = 1

    for pr in ready:
        pr_files = set(pr.files)
        wave_is_full = max_wave_size > 0 and len(current) >= max_wave_size
        if current and (current_files.intersection(pr_files) or wave_is_full):
            waves.append(
                {
                    "wave": wave_number,
                    "action": "merge_or_enable_automerge",
                    "prs": [item.number for item in current],
                    "changed_file_count": len(current_files),
                    "reason": "Ready PRs in this wave do not overlap by changed file.",
                }
            )
            wave_number += 1
            current = []
            current_files = set()
        current.append(pr)
        current_files.update(pr_files)

    if current:
        waves.append(
            {
                "wave": wave_number,
                "action": "merge_or_enable_automerge",
                "prs": [item.number for item in current],
                "changed_file_count": len(current_files),
                "reason": "Ready PRs in this wave do not overlap by changed file.",
            }
        )
    return waves


def _format_pr_numbers(numbers: list[int]) -> str:
    unique = sorted(set(numbers))
    if not unique:
        return "none"

    ranges: list[tuple[int, int]] = []
    start = unique[0]
    last = unique[0]
    for number in unique[1:]:
        if number == last + 1:
            last = number
            continue
        ranges.append((start, last))
        start = number
        last = number
    ranges.append((start, last))

    pieces: list[str] = []
    for start, end in ranges:
        if end - start >= 3:
            pieces.append(f"#{start}-#{end}")
        elif start == end:
            pieces.append(f"#{start}")
        else:
            pieces.extend(f"#{number}" for number in range(start, end + 1))

    rendered = ", ".join(pieces)
    if len(unique) > 12:
        rendered = f"{rendered} ({len(unique)} PRs)"
    return rendered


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
        pr.findings = []
        pr.overlaps_with = []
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


def build_land_plan(verdict: QueueVerdict, *, max_wave_size: int = 20) -> list[str]:
    steps: list[str] = []
    ready = [item for item in verdict.prs if item.decision == "allow_tool"]
    held = sorted([item for item in verdict.prs if item.decision == "hold_for_reaudit"], key=lambda item: item.number)
    blocked = sorted([item for item in verdict.prs if item.decision == "block_tool"], key=lambda item: item.number)

    waves = build_merge_waves(verdict, max_wave_size=max_wave_size)
    if len(ready) > 1:
        for wave in waves:
            prs_text = _format_pr_numbers([int(number) for number in wave["prs"]])  # type: ignore[union-attr]
            steps.append(f"Wave {wave['wave']}: merge or enable auto-merge for PRs {prs_text}.")
    else:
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
    from_file: str | Path | None = None,
) -> QueueVerdict:
    if from_file:
        prs, findings = load_queue_snapshot(from_file)
    else:
        prs, findings = collect_queue(repo, limit=limit)
    if findings:
        return QueueVerdict(
            decision="block_tool",
            summary="PR queue could not be inspected.",
            global_findings=findings,
            required_next_steps=["Use authenticated gh CLI or provide a valid queue snapshot with --from-file."],
        )
    return analyze_queue(prs, max_files=max_files, require_review=require_review)
