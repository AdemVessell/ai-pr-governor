from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .git_evidence import collect_evidence
from .models import Action
from .queue import build_land_plan, build_merge_waves, inspect_queue
from .rules import evaluate


VALID_ACTIONS: tuple[Action, ...] = ("open-pr", "push", "rebase", "merge-pr", "delete-branch")
VALID_COMMANDS = (*VALID_ACTIONS, "queue-status", "next", "land-plan")


def _print_text(verdict: object) -> None:
    data = verdict.to_dict()  # type: ignore[attr-defined]
    print(f"Decision: {data['decision']}")
    print(f"Action:   {data['action']}")
    print(f"Summary:  {data['summary']}")
    print()
    print("Findings:")
    for item in data["findings"]:
        print(f"- [{item['severity']}] {item['code']}: {item['message']}")
    if data["required_next_steps"]:
        print()
        print("Required next steps:")
        for step in data["required_next_steps"]:
            print(f"- {step}")


def _print_queue_text(verdict: object, *, next_only: bool = False) -> None:
    data = verdict.to_dict()  # type: ignore[attr-defined]
    print(f"Decision: {data['decision']}")
    print(f"Summary:  {data['summary']}")
    print(
        "Counts:   "
        f"{data['counts']['ready']} ready, "
        f"{data['counts']['held']} held, "
        f"{data['counts']['blocked']} blocked, "
        f"{data['counts']['total']} total"
    )
    if data["recommended_next"]:
        item = data["recommended_next"]
        print()
        print(f"Recommended next: PR #{item['number']} {item['title']}")
        if item.get("url"):
            print(f"URL: {item['url']}")
    if next_only:
        if data["required_next_steps"]:
            print()
            print("Required next steps:")
            for step in data["required_next_steps"]:
                print(f"- {step}")
        return

    print()
    print("Queue:")
    for item in data["prs"]:
        print(f"- PR #{item['number']} [{item['decision']}] {item['title']}")
        for finding in item["findings"]:
            print(f"  - [{finding['severity']}] {finding['code']}: {finding['message']}")
        if item["overlaps_with"]:
            print(f"  - overlaps with earlier PRs: {item['overlaps_with']}")
    if data["global_findings"]:
        print()
        print("Global findings:")
        for finding in data["global_findings"]:
            print(f"- [{finding['severity']}] {finding['code']}: {finding['message']}")
    if data["required_next_steps"]:
        print()
        print("Required next steps:")
        for step in data["required_next_steps"]:
            print(f"- {step}")


def _print_land_plan_text(verdict: object, *, max_wave_size: int = 20) -> None:
    data = verdict.to_dict()  # type: ignore[attr-defined]
    print(f"Decision: {data['decision']}")
    print(f"Summary:  {data['summary']}")
    print(
        "Counts:   "
        f"{data['counts']['ready']} ready, "
        f"{data['counts']['held']} held, "
        f"{data['counts']['blocked']} blocked, "
        f"{data['counts']['total']} total"
    )
    print()
    print("Land plan:")
    for index, step in enumerate(build_land_plan(verdict, max_wave_size=max_wave_size), start=1):  # type: ignore[arg-type]
        print(f"{index}. {step}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-gov",
        description="Pre-tool Git/PR governor for high-velocity AI coding agents.",
    )
    parser.add_argument("command", choices=VALID_COMMANDS, help="Git/PR action or queue command.")
    parser.add_argument("--repo", default=".", help="Path to the target Git repository.")
    parser.add_argument("--main-ref", default=None, help="Main/base ref, e.g. origin/main.")
    parser.add_argument("--max-files", type=int, default=12, help="Warn when PR diff exceeds this file count.")
    parser.add_argument("--limit", type=int, default=50, help="Maximum open PRs to inspect for queue commands.")
    parser.add_argument(
        "--wave-size",
        type=int,
        default=20,
        help="Maximum ready PRs per land-plan wave; use 0 to disable the cap.",
    )
    parser.add_argument(
        "--from-file",
        default=None,
        help="Analyze a saved queue JSON snapshot instead of calling gh pr list.",
    )
    parser.add_argument("--require-review", action="store_true", help="Treat unapproved review state as a queue hold.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    parser.add_argument(
        "--strict-exit",
        action="store_true",
        help="Exit 0 only for allow_tool, 2 for hold, 3 for block.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in {"queue-status", "next", "land-plan"}:
        verdict = inspect_queue(
            Path(args.repo),
            limit=args.limit,
            max_files=args.max_files,
            require_review=args.require_review,
            from_file=args.from_file,
        )
        if args.json:
            payload = verdict.to_dict()
            if args.command == "land-plan":
                payload["land_plan"] = build_land_plan(verdict, max_wave_size=args.wave_size)
                payload["merge_waves"] = build_merge_waves(verdict, max_wave_size=args.wave_size)
            print(json.dumps(payload, indent=2, sort_keys=True))
        else:
            if args.command == "land-plan":
                _print_land_plan_text(verdict, max_wave_size=args.wave_size)
            else:
                _print_queue_text(verdict, next_only=args.command == "next")
    else:
        evidence = collect_evidence(Path(args.repo), main_ref=args.main_ref)
        verdict = evaluate(args.command, evidence, max_files=args.max_files, main_ref=args.main_ref)

        if args.json:
            print(json.dumps(verdict.to_dict(), indent=2, sort_keys=True))
        else:
            _print_text(verdict)

    if not args.strict_exit:
        return 0
    if verdict.decision == "allow_tool":
        return 0
    if verdict.decision == "hold_for_reaudit":
        return 2
    return 3


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
