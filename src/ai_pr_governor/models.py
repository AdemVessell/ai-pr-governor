from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


Decision = Literal["allow_tool", "hold_for_reaudit", "block_tool"]
Action = Literal["open-pr", "push", "rebase", "merge-pr", "delete-branch"]


@dataclass
class PullRequestEvidence:
    available: bool = False
    number: int | None = None
    url: str | None = None
    base_ref: str | None = None
    head_sha: str | None = None
    is_draft: bool | None = None
    merge_state_status: str | None = None
    review_decision: str | None = None
    failing_checks: list[str] = field(default_factory=list)
    pending_checks: list[str] = field(default_factory=list)
    passing_checks: list[str] = field(default_factory=list)
    raw_error: str | None = None


@dataclass
class GitEvidence:
    repo_path: str
    in_git_repo: bool
    branch: str | None = None
    main_ref: str | None = None
    head_sha: str | None = None
    base_sha: str | None = None
    merge_base_sha: str | None = None
    ahead: int | None = None
    behind: int | None = None
    dirty: bool = False
    staged_files: list[str] = field(default_factory=list)
    unstaged_files: list[str] = field(default_factory=list)
    untracked_files: list[str] = field(default_factory=list)
    changed_files: list[str] = field(default_factory=list)
    conflict_marker_files: list[str] = field(default_factory=list)
    git_errors: list[str] = field(default_factory=list)
    pr: PullRequestEvidence = field(default_factory=PullRequestEvidence)

    @property
    def changed_file_count(self) -> int:
        return len(self.changed_files)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflict_marker_files)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Finding:
    severity: Literal["info", "warning", "critical"]
    code: str
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Verdict:
    action: Action
    decision: Decision
    summary: str
    findings: list[Finding] = field(default_factory=list)
    required_next_steps: list[str] = field(default_factory=list)
    evidence: GitEvidence | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        if self.evidence is not None:
            payload["evidence"] = self.evidence.to_dict()
        return payload


@dataclass
class QueuePullRequest:
    number: int
    title: str
    url: str | None = None
    base_ref: str | None = None
    head_ref: str | None = None
    head_sha: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    is_draft: bool = False
    merge_state_status: str | None = None
    review_decision: str | None = None
    changed_file_count: int = 0
    additions: int = 0
    deletions: int = 0
    files: list[str] = field(default_factory=list)
    failing_checks: list[str] = field(default_factory=list)
    pending_checks: list[str] = field(default_factory=list)
    passing_checks: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    overlaps_with: list[int] = field(default_factory=list)

    @property
    def decision(self) -> Decision:
        if any(item.severity == "critical" for item in self.findings):
            return "block_tool"
        if any(item.severity == "warning" for item in self.findings):
            return "hold_for_reaudit"
        return "allow_tool"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["decision"] = self.decision
        return payload


@dataclass
class QueueVerdict:
    decision: Decision
    summary: str
    prs: list[QueuePullRequest] = field(default_factory=list)
    recommended_next: QueuePullRequest | None = None
    global_findings: list[Finding] = field(default_factory=list)
    required_next_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "summary": self.summary,
            "prs": [item.to_dict() for item in self.prs],
            "recommended_next": self.recommended_next.to_dict() if self.recommended_next else None,
            "global_findings": [item.to_dict() for item in self.global_findings],
            "required_next_steps": self.required_next_steps,
            "counts": {
                "total": len(self.prs),
                "ready": sum(1 for item in self.prs if item.decision == "allow_tool"),
                "held": sum(1 for item in self.prs if item.decision == "hold_for_reaudit"),
                "blocked": sum(1 for item in self.prs if item.decision == "block_tool"),
            },
        }
