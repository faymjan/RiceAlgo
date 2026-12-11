#!/usr/bin/env bash
set -euo pipefail

# Cleanup uploaded INPUT_BASE/task_* folders older than INPUT_RETENTION_DAYS.
#
# Usage:
#   bash tools/cleanup_input_tasks.sh --dry-run
#   bash tools/cleanup_input_tasks.sh
#
# Env:
#   INPUT_RETENTION_DAYS=7
#   INPUT_BASE=/data/input

DRY_RUN=""
if [[ "${1-}" == "--dry-run" ]]; then
  DRY_RUN="--dry-run"
fi

# Try python3, fallback to python
PY_BIN="python3"
if ! command -v "$PY_BIN" >/dev/null 2>&1; then
  PY_BIN="python"
fi

exec "$PY_BIN" "$(dirname "$0")/cleanup_input_tasks.py" $DRY_RUN

