#!/usr/bin/env bash
# Offline only. The caller owns the isolated 8160 / 8167 inference servers.
set -euo pipefail
source "$(dirname "$0")/env.sh"
mkdir -p "$W"/{audit,logs,checks}
for port in 8160 8167; do
  curl --max-time 5 -sf "http://127.0.0.1:$port/health" > "$W/checks/$port.health"
done
python -c 'from lock_r3 import checked;print("R3:",checked())'
ruff check "$D" > "$W/checks/static.log"
TMPDIR="$W/checks" python -m pytest -p no:cacheprovider --basetemp="$W/checks/replay" --tb=short "$D" >"$W/checks/pytest.log" 2>&1
for phase in six full; do
    date -Iseconds
    echo "paired phase $phase"
    python -u "$D/replay47.py" "$phase" >>"$W/logs/$phase" 2>&1
    python "$D/score47.py" "$phase" |tee "$W/logs/$phase.grade"
done
date -Iseconds
python -u "$D/fastreg47.py" >>"$W/logs/fastreg" 2>&1
date -Iseconds
