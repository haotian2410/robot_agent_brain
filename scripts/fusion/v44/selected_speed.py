"""Separate speed and reproducibility runs on identical positive fixture inputs.

The Task name is fixed for the conditional models only. No JEV or memory gate
is used in this isolated measurement. The 180-case benchmark measures the
real front door. First-pass grades are never replaced by repeat grades.
"""
import concurrent.futures as cf, statistics, hashlib, threading, math, time, random,sys,os
import httpx
from common import *
from experiment import folder,one,load_row,write_row
from probe import gpu
from full import version
from profile44 import aggregate
from metrics44 import dist

PERF=R/'gpu_performance'
BATCHES=((1,4,8),(4,8,1),(8,1,4))
def subset():
    cases=input_rows('test')
    # Twice each for pickup, simple transfer, offset, color, hand, Open,
    # Close and single-point placement. Favor neither a model nor a gate.
    units=[]
    for group in [0,1,2,3,4,'Open','Close',8]:
        by=sorted((i for i,c in enumerate(cases) if c['expected'] and
               ((c['task']==group and c['group']==5) if isinstance(group,str) else c['group']==group)),
               key=lambda i:sha(('44-case',i)))
        assert by
        pair=[by[0],next(i for i in by[1:] if cases[i]['text'].isascii()!=cases[by[0]]['text'].isascii())]
        units.extend(pair)
    random.Random(2981).shuffle(units)
    return units
def freeze():
    ids=subset()
    doc=dict(test_hash=sha(input_rows('test')),ids=ids,batches=[list(t)for t in BATCHES])
    p=R/'inputs/profile.freeze.json'
    if p.exists():assert doc==read(p)
    else:save(p,doc)
    return ids
def scored(folder,p,v,level,rep):
    rpt=read(folder/'trial.json')
    assert rpt["path"]==p and rpt["version"]==v and rpt["level"]==level and rpt["rep"]==rep
    rows=[load_row(folder/f"{i:03}.json.gz") for i in rpt["ids"]]
    cases=input_rows('test')
    assert all(r['case_sha']==sha(cases[i]) and r['version']==v and r['path']==p for i,r in zip(rpt["ids"],rows,strict=True))
    return rpt,rows
def test(client,p,v,rep,level,samples,indices,table):
    d=PERF/'selected'/p/f"{level}-{rep}"
    if (d/'trial.json').exists():return scored(d,p,v,level,rep)
    if d.exists():d.rename(d.with_name(d.name+f"-incomplete-{time.time_ns()}"))
    d.mkdir(parents=True)
    def invoke(i):
        return one(client,p,v,i,samples[i],table[i])
    g=[];stop=threading.Event()
    watch=threading.Thread(target=gpu,args=(stop,g))
    try:
        watch.start()
        t=time.monotonic()
        with cf.ThreadPoolExecutor(max_workers=level) as pool:
            results=list(pool.map(invoke,indices))
        elapsed=time.monotonic()-t
    finally:
        stop.set()
        watch.join()
    for i,r in zip(indices,results,strict=True):
        write_row(d/f"{i:03}.json.gz",r)
    assert all(r["status"]!="technical" for r in results)
    ok=sum(r['correct'] for r in results)
    rpt=dict(level=level,rep=rep,path=p,version=v,seconds=elapsed,n=len(indices),ids=indices,gpu=g,correct=ok,
        rows=[dict(idx=x['idx'],wall=x['wall'],timings=x.get('timings'),usage=x.get('usage'),valid=x['status']=='ready',
                correct=x['correct'],raw_digest=sha(x.get('raw')),normalized=sha(x.get('values'))) for x in results])
    save(d/'trial.json',rpt)
    print('selected',p,level,rep,ok,round(elapsed,3),flush=True)
    return rpt,results
def report(p):
    base=PERF/'selected'/p
    result={}; v=version(p)
    for level in [1,4,8]:
        trials=[scored(base/f"{level}-{n}",p,v,level,n) for n in [1,2,3]]
        elapsed=sum(t['seconds'] for t,a in trials)
        obs=[r for _,rr in trials for r in rr]
        processes=[x for t,_ in trials for x in t['gpu']]
        field=lambda r: (r['status'],r.get('values'),r.get('reason') if r['status']!='ready' else None)
        tied=[]
        for idx in trials[0][0]['ids']:
            samples=[r for r in obs if r["idx"]==idx]
            assert len(samples)==3
            tied.append(dict(idx=idx,equal=len({sha(field(s)) for s in samples})==1,correct=sum(s["correct"] for s in samples)))
        result[str(level)]=dict(n=len(obs),correct=sum(r['correct'] for r in obs),
            proposed=sum('values' in r for r in obs),seconds=elapsed,
            good_rps=sum(r['correct'] for r in obs)/elapsed,rps=len(obs)/elapsed,
            latency=dist(r['wall'] for r in obs),consistency=sum(x['equal'] for x in tied),tied=tied,
            gpu_util=statistics.mean([r[3]for r in processes]) if processes else None,peak_mib=max([x[1]for x in processes],default=None),
            input_tokens=dist(r['usage']['prompt_tokens'] for r in obs),
            **{f:dist(r["timings"].get(f) for r in obs) for f in ('cache_n','prompt_n','predicted_n','predicted_per_second','prompt_ms','predicted_ms')})
    save(base/'summary.json',dict(path=p,v=v,levels=result))
def run(p):
    tag=MODELS[p]
    v=version(p); ids=freeze();raw=input_rows('test')
    fixed={i:dict(task=raw[i]['task']) for i in ids}
    with httpx.Client(trust_env=False,timeout=180) as c:
        assert c.get((BIG if tag=='27b' else SMALL)+'/models').json()['data'][0]['id']=='v44-'+tag
        for rep,batch in enumerate(BATCHES,1):
            order=list(ids)
            random.Random(2026+rep).shuffle(order)
            for level in batch:test(c,p,v,rep,level,raw,order,fixed)
    report(p)
if __name__=='__main__':
    if sys.argv[1]=='freeze':print(freeze())
    else:
        for p in sys.argv[1]:run(p)

