# Changelog

## 0.2.0 - Public Alpha

- Add whole-queue commands: `queue-status`, `next`, and `land-plan`.
- Add offline queue snapshot analysis with `--from-file`.
- Add bounded merge-wave planning with `--wave-size`.
- Hold unknown GitHub mergeability instead of treating it as ready.
- Block dirty/conflicted GitHub merge states.
- Add high-volume queue stress coverage.
- Document the recommended high-velocity solo-agent workflow.

## 0.1.0

- Add local Git/PR action gates for `open-pr`, `push`, `rebase`, `merge-pr`,
  and `delete-branch`.
- Add JSON output and strict exit codes for agent wrappers.
- Add local Git evidence checks for stale branches, dirty worktrees, conflict
  markers, draft PRs, failing checks, and pending checks.
