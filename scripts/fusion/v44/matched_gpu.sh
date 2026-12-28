#!/usr/bin/env bash
# Isolate the latency penalty of fitting another model beside a resident 27B.
# Own processes only. Never send a request to the idle co-resident 27B.
set -euo pipefail
source "$(dirname "$0")/integrate.sh"
test ! -e "$R/runtime/18112.pid"
for test in shared dedicated; do
    if [[ "$test" == shared ]];then
        ensure_big text
        layers=auto
    else
        if [[ -e "$R/runtime/18127.pid" ]];then stop_owned 18127;fi
        layers=99
    fi
    tags=(Qwen3.5-4B Qwen3.5-9B gemma-4-E4B-it)
    if [[ "$test" == dedicated ]];then tags=(gemma-4-E4B-it Qwen3.5-9B Qwen3.5-4B);fi
    for tag in "${tags[@]}";do
        if python - "$tag" "$test" <<'PY'
from common import R,read
import sys
file=R/f"gpu_performance/{sys.argv[1]}-{sys.argv[2]}.json"
sys.exit(0 if file.exists() and read(file).get("done") else 1)
PY
        then
            if [[ "$tag" == Qwen3.5-4B && "$test" == shared && ! -s "$R/semantic_slots/description/4b-scenes/summary.json" ]];then
                start_owned "$tag" 18112 4096 1 "$layers"
                python "$D/meter.py" "4b-description" python -u "$D/desc_full.py"
                stop_owned 18112
            fi
            continue
        fi
        start_owned "$tag" 18112 4096 1 "$layers"
        python "$D/meter.py" "$test-$tag" python -u -c 'import sys;from probe import trial,SMALL;trial(sys.argv[1],SMALL,sys.argv[2],(1,),3)' "$tag" "$test"
        if [[ "$tag" == Qwen3.5-4B && "$test" == shared ]];then
            python "$D/meter.py" "4b-description" python -u "$D/desc_full.py"
        fi
        stop_owned 18112
    done
done
python "$D/matched_gpu.py"
