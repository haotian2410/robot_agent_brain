#!/usr/bin/env bash
# All supplementary tests are bounded and read only the same frozen task views.
set -euo pipefail
source "$(dirname "$0")/queue.sh"
if [[ -f "$R/runtime/18127.pid" || -f "$R/runtime/18112.pid" ]]; then echo "Finish the previous stage first.";exit 1;fi
python "$D/field.py" freeze
python "$D/field.py" gate
python "$D/selected_speed.py" freeze
test_tag(){
  local name=$1 port=$2 group=$3
  if python - "$group" <<'PY'
import sys
from common import R, read
from full import version
for path in sys.argv[1]:
    f=R/f'blind_test/web_only/{path}-{version(path)}/report.json'
    g=R/f'gpu_performance/selected/{path}/summary.json'
    typed=R/'semantic_slots'/'description'/'typed'
    data=[] if path=='C' else [(k,version(path))for k in ('test','blind')]
    if path in 'FG':data.append(('test',{'F':'P6','G':'P7'}[path]))
    if not all((typed/f'{k}-{path}-{v}'/'summary.json').is_file()for k,v in data):
        sys.exit(1)
    if not (f.exists() and g.exists() and read(f)['n']==100 and
            all(read(g)['levels'][str(n)]['n']==48 for n in (1,4,8))):
        sys.exit(1)
PY
  then echo "complete: $group";return;fi
  start_owned "$name" "$port" 32768 16 99
  python "$D/meter.py" "selected-$group" python -u "$D/selected_speed.py" "$group"
  python "$D/meter.py" "field-$group" python -u "$D/field.py" "$group"
  python "$D/meter.py" "typed-$group" python -u "$D/typed44.py" "$group"
  stop_owned "$port"
}
test_tag 27b 18127 CDE
test_tag Qwen3.5-4B 18112 F
test_tag Qwen3.5-9B 18112 G
test_tag gemma-4-E4B-it 18112 HI
bash "$D/perf_compare.sh"
python "$D/profile44.py"
