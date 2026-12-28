#!/bin/bash
# Foreground, bounded experiment only. Reuses checked artifacts of this run.
set -euo pipefail
source "$(dirname "$0")/env.sh"
ready() {
    local port=$1 pid=$2
    for t in {1..360}; do
        if ! kill -0 "$pid" 2>/dev/null; then
            tail -20 "$(cat "$R/runtime/$port.log")"
            return 1
        fi
        if curl --noproxy '*' -fsS "http://127.0.0.1:$port/health" 2>/dev/null | grep -q '"ok"'; then return 0; fi
        sleep 1
    done
    return 1
}
start_owned() {
    local name=$1 port=$2
    if [[ -s "$R/runtime/$port.pid" ]] && kill -0 "$(cat "$R/runtime/$port.pid")" 2>/dev/null; then
        echo "Live process detected, will not replace it." >&2
        return 1
    fi
    if [[ "$name" != 27b ]]; then
        python - "$name" <<'PY'
from storage import Pool
from common import read,R
import sys
pool=Pool(R); tag=sys.argv[1]; p=pool.assert_owner(tag); spec=pool.spec[tag]
assert p.suffix==".gguf" and p.stat().st_size==spec["size"]
assert any(e["event"]=="verified" and e["model"]==tag and e["sha256"]==spec["sha256"] for e in read(pool.log))
PY
    fi
    bash "$D/serve.sh" "$@" &
    local pid=$!
    ready "$port" "$pid"
    curl --noproxy '*' -fsS "http://127.0.0.1:$port/v1/models" > "$R/runtime/$port.meta"
    nvidia-smi --query-gpu=timestamp,name,driver_version,memory.used,memory.free --format=csv
}
stop_owned(){ python "$D/stop.py" "$1"; }
formal(){
    touch "$R/pause-download"
    trap 'rm -f "$R/pause-download"' EXIT
    python -u "$D/probe.py" "$1" formal
    rm -f "$R/pause-download"
    trap - EXIT
}
series() {
    local name=$1 paths=$2
    if [[ -e "$R/logs/$name.module.done" ]]; then return; fi
    echo "Begin $paths $name" "$(date -Is)"
    start_owned "$name" 18112 32768 16
    python -u "$D/probe.py" "$name"
    formal "$name"
    for stage in screen test blind; do
        python -u "$D/experiment.py" "$paths" "$stage" | tee -a "$R/logs/$paths-$stage.log"
    done
    stop_owned 18112
    date -Is > "$R/logs/$name.module.done"
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    for part in "$@"; do
        case "$part" in
            27b)
                formal 27b
                if ! DEST=regression/pilot python -u "$D/full.py" D 64 9 121 145 114 >"$R/logs/fullpilot.log" 2>&1; then
                    echo 'Pilot needs investigation, see fullpilot.log'
                fi
                stop_owned 18127 ;;
            F) series Qwen3.5-4B F ;;
            G) series Qwen3.5-9B G ;;
            HI) series gemma-4-E4B-it HI ;;
            *) echo "Unknown queue part $part"; exit 1 ;;
        esac
    done
fi
