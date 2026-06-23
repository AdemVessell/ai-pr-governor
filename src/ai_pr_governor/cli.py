from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .git_evidence import collect_evidence
from .models import Action
from .rules import evaluate


VALID_ACTIONS: tuple[Action, ...] = ("open-pr", "push", "rebase", "merge-pr", "delete-branch")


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pr-gov",
        description="Pre-tool Git/PR governor for high-velocity AI coding agents.",
    )
    parser.add_argument("action", choices=VALID_ACTIONS, help="Git/PR action the agent wants to perform.")
    parser.add_argument("--repo", default=".", help="Path to the target Git repository.")
    parser.add_argument("--main-ref", default=None, help="Main/base ref, e.g. origin/main.")
    parser.add_argument("--max-files", type=int, default=12, help="Warn when PR diff exceeds this file count.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON.")
    parser.add_argument(
        "--strict-exit",
        action="store_true",
        help="Exit 0 only for allow_tool, 2 for hold, 3 for block.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    evidence = collect_evidence(Path(args.repo), main_ref=args.main_ref)
    verdict = evaluate(args.action, evidence, max_files=args.max_files, main_ref=args.main_ref)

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

