from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import GitEvidence, PullRequestEvidence


def _run(args: list[str], cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    return _run(["git", *args], cwd)


def _first_existing_ref(cwd: Path, candidates: list[str]) -> str | None:
    for ref in candidates:
        code, out, _ = _git(["rev-parse", "--verify", ref], cwd)
        if code == 0 and out:
            return ref
    return None


def _parse_porcelain(status: str) -> tuple[list[str], list[str], list[str]]:
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    for line in status.splitlines():
        if not line:
            continue
        marker = line[:2]
        path = line[3:] if len(line) > 3 else ""
        if marker == "??":
            untracked.append(path)
            continue
        if marker[0] != " ":
            staged.append(path)
        if marker[1] != " ":
            unstaged.append(path)
    return staged, unstaged, untracked


def _scan_conflict_markers(cwd: Path, paths: list[str]) -> list[str]:
    hits: list[str] = []
    markers = ("<<<<<<< ", "=======", ">>>>>>> ")
    for rel in paths:
        path = cwd / rel
        if not path.is_file():
            continue
        try:
            if path.stat().st_size > 1_000_000:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if any(marker in text for marker in markers):
            hits.append(rel)
    return sorted(set(hits))


def _ahead_behind(cwd: Path, base_ref: str) -> tuple[int | None, int | None]:
    code, out, _ = _git(["rev-list", "--left-right", "--count", f"{base_ref}...HEAD"], cwd)
    if code != 0 or not out:
        return None, None
    left, right = out.split()
    # left = commits base has that HEAD does not; right = commits HEAD has that base does not
    return int(right), int(left)


def _collect_pr(cwd: Path) -> PullRequestEvidence:
    if not shutil.which("gh"):
        return PullRequestEvidence(raw_error="gh CLI not found")
    fields = [
        "baseRefName",
        "headRefOid",
        "isDraft",
        "mergeStateStatus",
        "number",
        "reviewDecision",
        "statusCheckRollup",
        "url",
    ]
    code, out, err = _run(["gh", "pr", "view", "--json", ",".join(fields)], cwd)
    if code != 0:
        return PullRequestEvidence(raw_error=err or out or "gh pr view failed")
    try:
        data: dict[str, Any] = json.loads(out)
    except json.JSONDecodeError as exc:
        return PullRequestEvidence(raw_error=f"gh JSON parse failed: {exc}")

    failing: list[str] = []
    pending: list[str] = []
    passing: list[str] = []
    for check in data.get("statusCheckRollup") or []:
        name = str(check.get("name") or check.get("workflowName") or "unknown")
        conclusion = str(check.get("conclusion") or "").upper()
        status = str(check.get("status") or "").upper()
        if conclusion in {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED"}:
            failing.append(name)
        elif status and status != "COMPLETED":
            pending.append(name)
        elif conclusion in {"SUCCESS", "NEUTRAL", "SKIPPED"}:
            passing.append(name)

    return PullRequestEvidence(
        available=True,
        number=data.get("number"),
        url=data.get("url"),
        base_ref=data.get("baseRefName"),
        head_sha=data.get("headRefOid"),
        is_draft=data.get("isDraft"),
        merge_state_status=data.get("mergeStateStatus"),
        review_decision=data.get("reviewDecision"),
        failing_checks=sorted(failing),
        pending_checks=sorted(pending),
        passing_checks=sorted(passing),
    )


def collect_evidence(repo: str | os.PathLike[str], *, main_ref: str | None = None) -> GitEvidence:
    cwd = Path(repo).resolve()
    evidence = GitEvidence(repo_path=str(cwd), in_git_repo=False)

    code, out, err = _git(["rev-parse", "--show-toplevel"], cwd)
    if code != 0:
        evidence.git_errors.append(err or "not a git repository")
        return evidence

    cwd = Path(out).resolve()
    evidence.repo_path = str(cwd)
    evidence.in_git_repo = True

    for attr, args in (
        ("branch", ["rev-parse", "--abbrev-ref", "HEAD"]),
        ("head_sha", ["rev-parse", "HEAD"]),
    ):
        code, out, err = _git(args, cwd)
        if code == 0:
            setattr(evidence, attr, out)
        else:
            evidence.git_errors.append(err)

    detected_main = main_ref or _first_existing_ref(
        cwd,
        ["origin/main", "origin/master", "main", "master"],
    )
    evidence.main_ref = detected_main
    if detected_main:
        code, out, err = _git(["rev-parse", detected_main], cwd)
        if code == 0:
            evidence.base_sha = out
        else:
            evidence.git_errors.append(err)
        code, out, err = _git(["merge-base", detected_main, "HEAD"], cwd)
        if code == 0:
            evidence.merge_base_sha = out
        else:
            evidence.git_errors.append(err)
        evidence.ahead, evidence.behind = _ahead_behind(cwd, detected_main)
        code, out, _ = _git(["diff", "--name-only", f"{detected_main}...HEAD"], cwd)
        if code == 0:
            evidence.changed_files = sorted(x for x in out.splitlines() if x)
    else:
        evidence.git_errors.append("could not detect main ref")

    code, out, err = _git(["status", "--porcelain"], cwd)
    if code == 0:
        staged, unstaged, untracked = _parse_porcelain(out)
        evidence.staged_files = sorted(staged)
        evidence.unstaged_files = sorted(unstaged)
        evidence.untracked_files = sorted(untracked)
        evidence.dirty = bool(staged or unstaged or untracked)
    else:
        evidence.git_errors.append(err)

    marker_paths = sorted(set(evidence.changed_files + evidence.staged_files + evidence.unstaged_files))
    evidence.conflict_marker_files = _scan_conflict_markers(cwd, marker_paths)
    evidence.pr = _collect_pr(cwd)
    return evidence

