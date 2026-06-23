from __future__ import annotations

from .models import Action, Finding, GitEvidence, Verdict


def _critical(code: str, message: str, **evidence: object) -> Finding:
    return Finding("critical", code, message, evidence)


def _warning(code: str, message: str, **evidence: object) -> Finding:
    return Finding("warning", code, message, evidence)


def _info(code: str, message: str, **evidence: object) -> Finding:
    return Finding("info", code, message, evidence)


def _base_findings(e: GitEvidence) -> list[Finding]:
    findings: list[Finding] = []
    if not e.in_git_repo:
        return [_critical("not_git_repo", "Current directory is not inside a Git repository.")]
    if e.git_errors:
        findings.append(_warning("git_errors", "Some Git evidence could not be collected.", errors=e.git_errors))
    if e.has_conflicts:
        findings.append(
            _critical(
                "conflict_markers_present",
                "Conflict markers are present in changed files.",
                files=e.conflict_marker_files,
            )
        )
    return findings


def _pr_findings(e: GitEvidence) -> list[Finding]:
    pr = e.pr
    findings: list[Finding] = []
    if not pr.available:
        findings.append(_warning("pr_evidence_unavailable", "GitHub PR evidence is unavailable.", error=pr.raw_error))
        return findings
    if pr.is_draft:
        findings.append(_warning("pr_is_draft", "PR is still marked draft.", number=pr.number))
    merge_state = (pr.merge_state_status or "UNKNOWN").upper()
    if merge_state == "UNKNOWN":
        findings.append(
            _warning(
                "mergeability_unknown",
                "GitHub mergeability is unknown; merge evidence is not fresh enough.",
                merge_state_status=pr.merge_state_status,
            )
        )
    elif merge_state == "DIRTY":
        findings.append(
            _critical(
                "merge_conflict",
                "GitHub reports merge conflicts for this PR.",
                merge_state_status=pr.merge_state_status,
            )
        )
    elif merge_state not in {"CLEAN", "HAS_HOOKS"}:
        findings.append(
            _critical(
                "pr_not_mergeable",
                "GitHub reports the PR is not currently cleanly mergeable.",
                merge_state_status=pr.merge_state_status,
            )
        )
    if pr.failing_checks:
        findings.append(_critical("ci_failing", "Required or visible checks are failing.", checks=pr.failing_checks))
    if pr.pending_checks:
        findings.append(_warning("ci_pending", "Checks are still pending.", checks=pr.pending_checks))
    if e.head_sha and pr.head_sha and e.head_sha != pr.head_sha:
        findings.append(
            _warning(
                "local_head_not_pr_head",
                "Local HEAD differs from the PR head SHA.",
                local_head=e.head_sha,
                pr_head=pr.head_sha,
            )
        )
    return findings


def _decision_from(findings: list[Finding]) -> str:
    if any(item.severity == "critical" for item in findings):
        return "block_tool"
    if any(item.severity == "warning" for item in findings):
        return "hold_for_reaudit"
    return "allow_tool"


def _steps_for(findings: list[Finding]) -> list[str]:
    steps: list[str] = []
    codes = {item.code for item in findings}
    if "not_git_repo" in codes:
        steps.append("Run inside the target Git repository.")
    if "conflict_markers_present" in codes:
        steps.append("Resolve conflict markers and rerun the gate.")
    if "dirty_worktree" in codes:
        steps.append("Commit, stash, or intentionally include dirty worktree changes before continuing.")
    if "branch_behind_main" in codes:
        steps.append("Rebase or merge the current main ref, then rerun tests/checks.")
    if "no_branch_delta" in codes:
        steps.append("Create commits on a feature branch before opening a PR.")
    if "large_diff" in codes:
        steps.append("Split, stack, or batch the change before asking an agent to open/merge it.")
    if "pr_evidence_unavailable" in codes:
        steps.append("Install/authenticate gh or provide PR status evidence manually.")
    if "ci_failing" in codes:
        steps.append("Inspect failing CI checks and fix the matching cause before merge.")
    if "ci_pending" in codes:
        steps.append("Wait for pending checks to finish on the current PR head.")
    if "merge_conflict" in codes:
        steps.append("Rebase the PR onto current main and resolve merge conflicts.")
    if "pr_not_mergeable" in codes:
        steps.append("Refresh/rebase the PR and resolve GitHub mergeability blockers.")
    if "local_head_not_pr_head" in codes:
        steps.append("Fetch/checkout the PR head or push local HEAD so evidence matches the PR.")
    if "protected_branch" in codes:
        steps.append("Use a feature branch or integration branch; do not let agents mutate main directly.")
    return steps


def evaluate(
    action: Action,
    evidence: GitEvidence,
    *,
    max_files: int = 12,
    main_ref: str | None = None,
) -> Verdict:
    findings = _base_findings(evidence)
    main_name = main_ref or evidence.main_ref or "main"

    if evidence.in_git_repo:
        if evidence.branch in {"main", "master"} and action in {"open-pr", "push", "rebase"}:
            findings.append(
                _warning(
                    "protected_branch",
                    "The current branch is the default branch; high-velocity agent work should use a feature or integration branch.",
                    branch=evidence.branch,
                )
            )
        if evidence.dirty and action in {"open-pr", "push", "rebase", "merge-pr", "delete-branch"}:
            findings.append(
                _warning(
                    "dirty_worktree",
                    "Worktree has uncommitted changes; current action evidence is not stable.",
                    staged=evidence.staged_files,
                    unstaged=evidence.unstaged_files,
                    untracked=evidence.untracked_files,
                )
            )
        if evidence.behind and evidence.behind > 0 and action in {"open-pr", "push", "merge-pr"}:
            findings.append(
                _warning(
                    "branch_behind_main",
                    "Branch is behind the main ref; stale-base actions are not warranted.",
                    main_ref=main_name,
                    behind=evidence.behind,
                )
            )
        if (evidence.ahead or 0) <= 0 and action == "open-pr":
            findings.append(_critical("no_branch_delta", "No commits ahead of main; opening a PR is unwarranted."))
        if evidence.changed_file_count > max_files and action in {"open-pr", "merge-pr"}:
            findings.append(
                _warning(
                    "large_diff",
                    "Diff is large for a high-velocity PR; stack or batch before merge.",
                    changed_file_count=evidence.changed_file_count,
                    max_files=max_files,
                )
            )

    if action == "merge-pr":
        findings.extend(_pr_findings(evidence))
        if evidence.pr.available and not evidence.pr.passing_checks:
            findings.append(
                _warning(
                    "no_passing_ci_evidence",
                    "No passing CI checks were observed for the current PR head.",
                )
            )

    if action == "delete-branch":
        if evidence.branch in {"main", "master"}:
            findings.append(_critical("delete_default_branch", "Deleting the default branch is never warranted."))
        if evidence.pr.available and evidence.pr.merge_state_status not in {"MERGED", "UNKNOWN", None}:
            findings.append(
                _warning(
                    "branch_not_proven_landed",
                    "PR is not proven merged; branch deletion should wait.",
                    merge_state_status=evidence.pr.merge_state_status,
                )
            )

    if action == "rebase" and evidence.dirty:
        findings.append(_critical("rebase_dirty_worktree", "Rebase with a dirty worktree is blocked."))

    decision = _decision_from(findings)
    summary = {
        "allow_tool": f"{action} is warranted by current local evidence.",
        "hold_for_reaudit": f"{action} needs fresher or more complete evidence before proceeding.",
        "block_tool": f"{action} is not warranted by current evidence.",
    }[decision]
    if not findings:
        findings.append(_info("no_blockers_found", "No local blockers were found."))

    return Verdict(
        action=action,
        decision=decision,  # type: ignore[arg-type]
        summary=summary,
        findings=findings,
        required_next_steps=_steps_for(findings),
        evidence=evidence,
    )
