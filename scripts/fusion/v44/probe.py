"""Measure server throughput, without mixing it with serial planner latency."""
import concurrent.futures as cf
import gzip
import sys
import time
import statistics
import subprocess
import threading
import httpx
from common import R, save, read, input_rows, BIG, SMALL
from robot_agent_brain.v4.light import parameters, unpack
from jsonschema import Draft202012Validator

def gpu(stop, dest):
    while not stop.is_set():
        try:
            result=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used,memory.free,utilization.gpu,power.draw','--format=csv,noheader,nounits'],text=True,timeout=4)
            dest.append([time.time(),*[float(a) for a in result.splitlines()[0].split(',')]])
        except Exception: pass
        stop.wait(.7)

def trial(tag,service,label,levels=(1,4,8,16),repeat=1):
    f=R/f"gpu_performance/{tag}-{label}.json"
    cases=input_rows("dev")[:16]
    api=httpx.Client(timeout=150,trust_env=False)
    alias="v44-"+tag
    assert api.get(service+"/models").json()["data"][0]["id"]==alias
    old=None
    requested={(level,rep+1) for level in levels for rep in range(repeat)}
    seen=set()
    if f.exists():
        old=read(f)
        assert (old['model'],old['service'],old['label'])==(tag,service,label)
        for part in old['trials']:
            key=(part['level'],part['rep'])
            assert key in requested and key not in seen
            assert [z['idx'] for z in part['records']]==list(range(len(cases)))
            seen.add(key)
        if old.get("done"):
            assert seen==requested
            api.close()
            return old
        if len(old["trials"])==len(levels)*repeat:
            clean=[x for x in old["trials"] if all(r.get("reason")=="stop" for r in x["records"])]
            if clean:
                old.update(done=True,selected=max(clean,key=lambda t:t["throughput"])["level"])
                save(f,old)
                api.close()
                return old
    target=old["trials"] if old else []
    def issue(data):
        i,row=data
        payload=parameters(row['text'],row['task'],row['objects'],row['arms'],alias,"P2")
        start=time.monotonic()
        info=dict(idx=i)
        try:
            res=api.post(service+"/chat/completions",json=payload).raise_for_status().json()
            choice=res['choices'][0]
            info.update(usage=res["usage"],timings=res.get('timings',{}),raw=choice["message"]["content"],reason=choice['finish_reason'])
            if res.get('model')!=alias or choice['finish_reason']!='stop' or res.get('truncated'):raise ValueError("incomplete")
            Draft202012Validator(payload['response_format']['json_schema']['schema']).validate(__import__('json').loads(info['raw']))
        except Exception as e:info['error']=str(e)[:240]
        return dict(**info,seconds=time.monotonic()-start)
    meta=old or dict(model=tag,service=service,label=label,cold=issue((0,cases[0])),trials=target)
    for level in levels:
        for k in range(repeat):
            if (level,k+1) in seen:continue
            stop=threading.Event()
            samples=[]
            thread=threading.Thread(target=gpu,args=(stop,samples))
            thread.start()
            t=time.monotonic()
            try:
                with cf.ThreadPoolExecutor(level) as workers:
                    reports=list(workers.map(issue,enumerate(cases)))
                elapsed=time.monotonic()-t
            finally:
                stop.set()
                thread.join()
            good=sum('error' not in r for r in reports)
            row=dict(level=level,rep=k+1,seconds=elapsed,good=good,throughput=good/elapsed,
                     mean=statistics.mean(x["seconds"] for x in reports),records=reports,gpu=samples)
            target.append(row)
            print(tag,level,good,elapsed,row['throughput'],flush=True)
            save(f,meta)
    stable=[x for x in target if all(r.get("reason")=="stop" for r in x["records"])]
    if not stable:
        raise RuntimeError("No error-free GPU probe")
    meta.update(done=True,selected=max(stable,key=lambda x:x['throughput'])['level'])
    save(f,meta)
    api.close()
    return meta

if __name__=="__main__":
    tag=sys.argv[1]
    label=sys.argv[2] if len(sys.argv)>2 else "probe"
    trial(tag,BIG if tag=="27b" else SMALL,label,(1,4,8,16) if label=="probe" else (1,4,8),1 if label=="probe" else 3)
