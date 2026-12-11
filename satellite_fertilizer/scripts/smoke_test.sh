#!/usr/bin/env bash
set -euo pipefail

HOST=${HOST:-http://127.0.0.1:8000}
TIF=${1:-}

if [[ -z "${TIF}" || ! -f "${TIF}" ]]; then
  echo "Usage: $0 /path/to/input.tif"
  exit 1
fi

# 1) start
resp=$(curl -sS -F "image=@${TIF}" -F "fertilizer_type=urea" -F "levels=3" "${HOST}/api/start-prescription")
echo "START_RESP=${resp}"

task_id=$(python - <<PY
import json,sys
j=json.loads(sys.argv[1])
print((j.get('data') or {}).get('task_id') or j.get('task_id') or '')
PY
"${resp}")

if [[ -z "${task_id}" ]]; then
  echo "Failed to get task_id" >&2
  exit 2
fi

echo "task_id=${task_id}"

# 2) poll progress
for i in $(seq 1 300); do
  pr=$(curl -sS "${HOST}/api/progress/${task_id}")
  status=$(python - <<PY
import json,sys
j=json.loads(sys.argv[1])
#兼容：progress接口既可能把数据放在顶层，也可能在 data 里
x=j.get('data') or j
print(x.get('status') or '')
PY
"${pr}")
  pct=$(python - <<PY
import json,sys
j=json.loads(sys.argv[1])
x=j.get('data') or j
print(x.get('pct') or 0)
PY
"${pr}")
  echo "[${i}] status=${status} pct=${pct}"
  if [[ "${status}" == "finished" ]]; then
    echo "DONE"
    echo "${pr}"
    # 3) check first outputs url
    python - <<PY
import json,sys
j=json.loads(sys.argv[1])
x=j.get('data') or j
res=x.get('result') or {}
outs=res.get('outputs') or []
if not outs:
    print('No outputs found in result.outputs')
    raise SystemExit(3)
print('First output:', outs[0])
print('URL:', outs[0].get('url'))
PY
"${pr}"
    exit 0
  fi
  if [[ "${status}" == "error" ]]; then
    echo "ERROR"
    echo "${pr}"
    exit 4
  fi
  sleep 1
done

echo "Timeout waiting for task" >&2
exit 5
