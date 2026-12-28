"""Isolated latency, hardware counters and capacity. Count every attempted request."""
import csv
import statistics
from collections import defaultdict,Counter
from pathlib import Path
from common import MODELS, R, read, save
from metrics44 import dist

ROOT = R / 'gpu_performance'
def avg(values):
    data=[v for v in values if v is not None]
    return statistics.mean(data) if data else None

def aggregate(tests):
    # Trials are equal-sized, sequential batches. Never average rates.
    n=sum(len(t['records']) for t in tests)
    seconds=sum(t['seconds'] for t in tests)
    rows=[r for t in tests for r in t['records']]
    gpu=[sample for t in tests for sample in t.get("gpu",[])]
    ok=sum('error' not in r for r in rows)
    assert ok==sum(t['good'] for t in tests)
    out=dict(n=n,good=ok,seconds=seconds,mean_rps=n/seconds,protocol_rps=ok/seconds,
        latency=dist(r['seconds'] for r in rows),
        mean_gpu_pct=avg(x[3] for x in gpu),peak_gpu_mib=max((x[1] for x in gpu),default=None),
        mean_board_power=avg(x[4] for x in gpu),samples=len(gpu),
        errors=[dict(rep=t["rep"],index=r["idx"],message=r["error"]) for t in tests for r in t['records'] if r.get('error')])
    for field in ('prompt_n','cache_n','prompt_ms','predicted_n','predicted_ms','predicted_per_second'):
        out[field]=dist((r.get('timings') or {}).get(field) for r in rows)
    out['input_tokens']=dist((r.get('usage') or {}).get("prompt_tokens") for r in rows)
    return out

def read_service(f):
    meta=read(f)
    with f.with_suffix('.csv').open() as s:
        items=list(csv.DictReader(s))
    if not items:return None
    def values(key):
        return [float(x[key]) for x in items if x.get(key)]
    span=float(items[-1]['utc_epoch'])-float(items[0]['utc_epoch'])
    service_info={}
    for port,entry in meta['services'].items():
        sec=values(port+'_user_system_seconds')
        service_info[port]=dict(layers=entry.get('layers'),log=entry.get('log'),
           rss_mib=max(values(port+'_rss_mib'),default=None),
           mean_cpu_pct=(sec[-1]-sec[0])/span*100 if span and len(sec)>1 else None)
    return dict(label=meta['label'],exit_code=meta.get('exit_code'),duration=span,start=meta['start'],n=len(items),
        disk_min_bytes=min(values('disk_free_bytes')),peak_gpu_mib=max(values('gpu_used_mib'),default=None),
        mean_gpu_pct=avg(values('gpu_percent')),mean_power=avg(values('watts')),
        services=service_info,source=str(f.relative_to(R)))

def summarize(output=True):
    evidence={}
    for m in sorted(set(MODELS.values())):
        e=evidence[m]={}
        for kind in ('probe','formal','cpu','selected'):
            p=ROOT / f'{m}-{kind}.json'
            if not p.exists():continue
            report=read(p)
            if not report.get("done"):continue
            samples=report["trials"]
            levels=sorted(set(t["level"] for t in samples))
            result={str(i):aggregate([t for t in samples if t["level"]==i]) for i in levels}
            e[kind]=dict(levels=result,first=report.get("cold"),preferred=report.get("selected"),source=str(p.relative_to(R)))
        if "cpu" in e:
            cpu=e["cpu"]["levels"]["1"];g=e['formal']["levels"]["1"]
            e["matched"]=dict(cpu_over_gpu=cpu["latency"]["mean"]/g["latency"]["mean"],
              cpu_n=cpu["n"],gpu_n=g["n"],cpu_valid=cpu["good"],gpu_valid=g["good"])
    sessions=[read_service(f) for f in sorted((ROOT/'sessions').glob("*.json")) if f.with_suffix('.csv').exists()]
    data=dict(note="Latency includes all attempts. Throughputs are count / summed elapsed time. Protocol validation is separate from semantic grading. GPU data is whole-board sampled data.",models=evidence,sessions=list(filter(None,sessions)))
    if output:save(ROOT/'summary.json',data)
    return data

if __name__=='__main__':
    a=summarize()
    for m,r in a['models'].items():
        print(m,[(k,round(v['latency']['mean'],3),round(v['protocol_rps'],3)) for k,v in r['formal']['levels'].items()])

