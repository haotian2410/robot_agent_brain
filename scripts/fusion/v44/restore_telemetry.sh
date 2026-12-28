#!/bin/bash
# Only supplement two incomplete *process counter* streams after an old dotted-name collision.
# Do not overwrite or merge any official latency/accuracy samples.
set -euo pipefail
source "$(dirname "$0")/integrate.sh"
test ! -e "$R/runtime/18112.pid"
test ! -e "$R/runtime/18127.pid"
for strategy in dedicated shared; do
    if [[ $strategy == dedicated ]]; then tag=Qwen3.5-9B; layers=99; else tag=Qwen3.5-4B; layers=auto; fi
    if [[ -s "$R/gpu_performance/$tag-telemetry-$strategy.json" ]]; then continue; fi
    if [[ $strategy == shared ]];then ensure_big text; fi
    start_owned "$tag" 18112 4096 1 "$layers"
    python "$D/meter.py" "telemetry-$strategy-$tag" python -u -c 'import sys;from probe import trial,SMALL;trial(sys.argv[1],SMALL,"telemetry-"+sys.argv[2],(1,),1)' "$tag" "$strategy"
    stop_owned 18112
    if [[ -s "$R/runtime/18127.pid" ]];then stop_owned 18127;fi
done
python - <<'PY'
from common import R, read, save
from profile44 import read_service,ROOT
from hardware44 import layer
matched=read(ROOT/'matched.json')
details=[]
for name,mode in [('Qwen3.5-9B','dedicated'),('Qwen3.5-4B','shared')]:
    base=matched['models'][name][mode]
    assert base['cpu_pct'] is None
    q=read(ROOT/f'{name}-telemetry-{mode}.json')
    assert q["model"]==name and q['done'] and len(q['trials'])==1 and q['trials'][0]['level']==1
    check=q['trials'][0]['records']
    original=read(R/base['evidence'])['trials'][0]['records']
    assert [(r["idx"],r['usage']['prompt_tokens']) for r in check]==[(r["idx"],r['usage']['prompt_tokens']) for r in original]
    meta=next(read_service(k)for k in (ROOT/'sessions').glob(f'telemetry-{mode}-{name}-*.json') if read(k).get('exit_code')==0)
    s=meta["services"]["18112"]
    assert layer(s)==base['layers'] and s['mean_cpu_pct'] and s['rss_mib']
    assert ("18127" in meta["services"])==(mode=="shared")
    details.append(dict(model=name,mode=mode,n=len(check),gpu_layers=layer(s),cpu_pct=s['mean_cpu_pct'],rss_mib=s['rss_mib'],device=meta['source']))
save(ROOT/'supplemental_monitoring.json',dict(note="ONE separate 16-request telemetry run per missing placement only. Not used for latency or task scoring.",records=details))
print(details)
PY
