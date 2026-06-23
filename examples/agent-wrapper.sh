#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-open-pr}"

if pr-gov "$ACTION" --strict-exit; then
  echo "Governor allowed $ACTION"
else
  code="$?"
  if [ "$code" = "2" ]; then
    echo "Governor held $ACTION for reaudit"
  elif [ "$code" = "3" ]; then
    echo "Governor blocked $ACTION"
  else
    echo "Governor failed unexpectedly"
  fi
  exit "$code"
fi

