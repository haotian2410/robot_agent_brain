#!/bin/bash
# Execute whole planning branches, not proxies inferred from an earlier stage.
set -euo pipefail
source "$(dirname "$0")/queue.sh"
model_name(){
    case "$1" in
        F) echo Qwen3.5-4B;;
        G) echo Qwen3.5-9B;;
        H|I) echo gemma-4-E4B-it;;
        A|B|C|D|E) echo 27b;;
        *) return 1;;
    esac
}
ensure_sidecar(){
    local name
    name="$(model_name "$1")"
    if [[ -e "$R/runtime/18112.pid" ]]; then
        if [[ "$(curl --noproxy '*' -fsS http://127.0.0.1:18112/v1/models | python -c 'import json,sys;print(json.load(sys.stdin)["data"][0]["id"])')" == "v44-$name" ]]; then return 0;fi
        stop_owned 18112
    fi
    if [[ "$name" != 27b ]]; then
        start_owned "$name" 18112 4096 1 "${LAYERS:-auto}"
    fi
}
ensure_big(){
    if [[ -e "$R/runtime/18127.pid" ]]; then
        python - "$1" <<'PY'
from common import R
from pathlib import Path
import sys
pid=int((R/'runtime/18127.pid').read_text())
cmd=(Path('/proc')/str(pid)/'cmdline').read_bytes().decode().split('\0')
assert 'v44-27b' in cmd and ('--mmproj' in cmd)==(sys.argv[1]=='vision') and cmd[cmd.index('--parallel')+1]=='1'
PY
    else
        start_owned 27b 18127 "${CONTEXT:-16384}" 1 "${MAIN_LAYERS:-99}" "$1"
    fi
}
path_tasks(){
    local path=$1
    ensure_sidecar "$path"
    if [[ "$stage" == full ]];then
        python "$D/meter.py" "full-$path" python -u "$D/full.py" "$path" >>"$R/logs/full-$path.log" 2>&1
        python "$D/full_grade.py" "$path" 
    elif [[ "$stage" == modes ]];then
        python "$D/meter.py" "modes-$path" python -u "$D/aligned.py" "$path" sim_truth >>"$R/logs/truth-$path.log" 2>&1
    elif [[ "$stage" == vision ]]; then
        python "$D/meter.py" "vision-$path" python -u "$D/aligned.py" "$path" sim_vision real >>"$R/logs/vision-$path.log" 2>&1
    elif [[ "$stage" == pilot ]]; then
        python -u "$D/replay.py" "$path" pilot >>"$R/logs/webpilot-$path.log" 2>&1
    elif [[ "$stage" == regression ]]; then
        python "$D/meter.py" "regression-$path" python -u "$D/replay.py" "$path" >>"$R/logs/regression-$path.log" 2>&1
    else return 1; fi
    echo "$stage $path complete $(date -Is)"
}
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    stage=$1
    paths=$2
    if [[ $stage == vision || $stage == points || $stage == regression || $stage == pilot ]];then ensure_big vision;else ensure_big text;fi
    if [[ $stage == points ]]; then
        ensure_sidecar A
        python "$D/meter.py" points python -u "$D/points.py" run >> "$R/logs/points.log" 2>&1
    else
        for ((ix=0;ix<${#paths};ix++));do path_tasks "${paths:$ix:1}";done
    fi
    if [[ -e "$R/runtime/18112.pid" ]]; then stop_owned 18112; fi
    if [[ "${LEAVE_OPEN:-0}" != 1 ]];then stop_owned 18127;fi
fi
