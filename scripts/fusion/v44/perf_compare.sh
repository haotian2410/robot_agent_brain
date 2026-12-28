#!/usr/bin/env bash
# Supplemental throughput measurements. Use an identical server build, context
# and 16 fixed requests. Never stop processes outside this run.
set -euo pipefail
source "$(dirname "$0")/queue.sh"
tags=('Qwen3.5-4B' 'Qwen3.5-9B' 'gemma-4-E4B-it')
if [[ -e "$R/runtime/18127.pid" || -e "$R/runtime/18112.pid" ]];then echo 'Finish the previous phase first.';exit 1;fi
for tag in "${tags[@]}"; do
    if python - "$tag" <<'PY'
from common import R, read
import sys
f=R/f"gpu_performance/{sys.argv[1]}-cpu.json"
sys.exit(0 if f.exists() and read(f).get("done") else 1)
PY
    then continue;fi
    CUDA_VISIBLE_DEVICES='' start_owned "$tag" 18112 32768 16 0
    python "$D/meter.py" "cpu-$tag" python -u -c 'import sys;from probe import trial,SMALL;trial(sys.argv[1],SMALL,"cpu",(1,),3)' "$tag"
    stop_owned 18112
done

