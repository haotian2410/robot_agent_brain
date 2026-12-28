"""Profile only software costs. Strict playback of recorded model HTTP responses.

Reject a changed prompt, handle exactly one response per request. The diagnostic
never replaces the latency or quality measurements taken using the real models.
"""
import cProfile
from contextlib import contextmanager
import json,sys,pstats,time,uuid
from unittest.mock import patch
import httpx
from common import ROOT,R,input_rows,read,sha,save,EMB
from robot_agent_brain.adapters import final_models_library as assets
from full import Runner
from experiment import load_row

@contextmanager
def inject(events,allow_shorter=False):
    orig=httpx.Client.send
    seen=[]
    def playback(self,request,*args,**kwargs):
        port=request.url.port
        if port not in (18127,18112,18100):
            return orig(self,request,*args,**kwargs)
        payload=json.loads(request.content)
        j=len(seen)
        entry=events[j]
        if entry["request"]!=payload:
            changed={k for k in payload.keys()|entry["request"].keys() if payload.get(k)!=entry["request"].get(k)}
            raise ValueError(('Prompt mismatch',entry["call"].get('stage'),str(changed)))
        seen.append(sha(payload))
        obj=entry['response']
        if request.url.path.endswith("embeddings"):
            response=json.loads(obj) if isinstance(obj,str) else obj
        else:
            a=entry['call']
            response={"model":payload['model'],"choices":[dict(finish_reason="stop",message=dict(content=obj))],
                      "usage":{k:a[k]for k in ('prompt_tokens','completion_tokens','total_tokens')if k in a}}
        return httpx.Response(200,json=response,request=request)
    with patch.object(httpx.Client,"send",playback):yield seen
    assert len(seen)==len(events) or (allow_shorter and 0<len(seen)<len(events)),(seen,len(events))
def rows(prof):
    for (f,line,name),(c,n,t,ct,_) in pstats.Stats(prof).stats.items():
        src=f.removeprefix(str(ROOT)+'/').split("/site-packages/")[-1]
        yield dict(file=src,line=line,func=name,n=n,own=t,total=ct)
def refresh_vectors(events,out):
    refreshed=[]
    for entry in events:
        if entry["call"]["stage"]=='task_router':
            # The Task classifier stores its decision, not the original vector.
            # Re-evaluate just this embedding once before the timed replay.
            cache=out/(sha(entry["request"])+".embedding.json")
            if not cache.exists():
                result=httpx.post(EMB+'/embeddings',json=entry['request'],timeout=10,trust_env=False).raise_for_status().json()
                save(cache,result)
            entry["response"]=read(cache)
            assert entry['request']['model']==entry['response']['model']
            refreshed.append(str(cache.relative_to(R)))
    return refreshed

def run(path,n):
    base=R/'full_scene'/path
    original=load_row(base/f'{n:03}-1.json.gz')['turns'][0]
    events=[read(base/'trace'/c['stage']/(c['request_id']+'.json')) for c in original['calls']]
    out=R/'gpu_performance'/'overhead'
    out.mkdir(parents=True,exist_ok=True)
    refreshed=refresh_vectors(events,out)
    temp=R/'runtime'/'overhead'/uuid.uuid4().hex
    obj=Runner(temp,path)
    c=input_rows('full')[n-1]
    assert not c.get('follow')
    records=[]
    prof=cProfile.Profile()
    verify=assets._tree_sha256
    def measure_tree(root,files):
        start=time.perf_counter()
        result=verify(root,files)
        reads.append(dict(seconds=time.perf_counter()-start,root=str(root),files=len(files),size=result[1],digest=result[0]))
        return result
    for j in range(4):
        reads=[]
        with inject(events) as seen,patch.object(assets,"_tree_sha256",measure_tree):
            if j==3:prof.enable()
            t=obj.one(c)['turns'][0]
            if j==3:prof.disable()
        def signature(v):
            r=v['result']
            return (r['outcome'],(r.get('plan')or{}).get('commands'),v['after'])
        assert signature(original)==signature(t)
        records.append(dict(requests=seen,reads=reads,time=t['seconds'],preflight=(t['result'].get('metrics',{}).get("direct_router") or {}).get("preflight_s"),
                            models=sum(a.get("elapsed_seconds")or 0 for a in t['calls'])))
    items=list(rows(prof))
    save(out/f'{path}-{n:03}.json',dict(path=path,n=n,case=sha(c),original=original['seconds'],new_embedding=refreshed,
         original_model=sum(a.get("elapsed_seconds")or 0 for a in original['calls']),timing=records[:3],
         profiled=records[3],process=str(temp.relative_to(R)),profile=sorted(items,key=lambda x:-x['total'])[:180],own=sorted(items,key=lambda x:-x['own'])[:40]))
    print(path,n,original['seconds'],[round(e['time'],3) for e in records])
    for k in ('total','own'):
        for item in sorted(items,key=lambda x:-x[k])[:12]:print(item['file'][-45:],item['func'][:48],item['n'],round(item[k],4))
if __name__=="__main__":
    for pair in sys.argv[1:]:run(pair[0],int(pair[1:]))

