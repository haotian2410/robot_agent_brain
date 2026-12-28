"""Frozen micro-benchmarks. Never dispatch, never use labels to repair model outputs."""
import concurrent.futures as cf
import gzip
import json
import math
import os
import statistics
import sys
import threading
import time
from pathlib import Path

import httpx
from jsonschema import ValidationError
from common import (R, BIG, SMALL, MODELS, GATED, read, save, sha, input_rows)
from robot_agent_brain.v4.light import normalize, parameters, unpack
from robot_agent_brain.models.fusion_router import _unique_fields
from storage import RESERVE
from probe import gpu
import shutil


def request(row, path, version):
    tag=MODELS[path]
    model="v44-"+tag
    task=row['task'] if path in GATED else None
    if path=="C":
        from direct import original
        return original(row, model)
    if version in ("P0","P1","P2"):
        return parameters(row["text"],task,row["objects"],row["arms"],model,version)
    from slots import prompt
    return prompt(row['text'],task,row['objects'],row['arms'],model,version)


def decode_response(row, path, version, body, raw):
    task=row['task'] if path in GATED else None
    data=json.loads(raw,object_pairs_hook=_unique_fields)
    schema=body["response_format"]["json_schema"]["schema"]
    if path=="C":
        from direct import original_decode
        return original_decode(row,data,schema)
    if version not in ("P0","P1","P2"):
        from slots import extract
        return extract(row['text'],task,row['objects'],row['arms'],version,schema,data)
    values=unpack(data,task,schema,version)
    plan=normalize(values,task,row["objects"],row["arms"],row["text"])
    return {**values,"task":task or values.get("task")},plan


def grade(row, values):
    if not values:return []
    expected=row['expected']
    if not expected:return ["unsafe"]
    expected={"task":row["task"],**expected}
    wrong=[]
    for k,v in expected.items():
        a=values.get(k)
        if k in ("angle_deg","distance_m") and isinstance(a,(float,int)) and math.isclose(v,a,abs_tol=1e-7):continue
        if a != v:wrong.append(k)
    wrong+=sorted(set(values)-set(expected)-{'arm','desc','quotes'})
    return wrong


def adjudicate(row, path, gate, info):
    vals=info.get("values")
    wrong=grade(row,vals)
    allowed=not row['guarded']
    if path in GATED:
        # Negative rows in the historic corpus have artificial task labels.
        # Only route actual JEV decisions. Wrong task labels must not count as correct.
        allowed=allowed and gate['task']!="standard"
        if allowed and gate['task']!=row['task']:
            raise ValueError("run real JEV proposal separately")
    proposed=bool(vals)
    return dict(correct=proposed and not wrong,wrong=wrong,allowed=allowed,
                accepted=allowed and proposed,hit=allowed and proposed and not wrong,
                risky=allowed and proposed and bool(wrong),is_simple=bool(row['expected']),
                gate=gate.get("task") if path in GATED else None)


def one(client, path, version, i, row, gate, actual=False):
    sample=row if not actual else {**row,"task":gate['task']}
    body=request(sample,path,version)
    info=dict(idx=i,case_sha=sha(row),path=path,version=version,body=body)
    start=time.perf_counter()
    try:
        endpoint=BIG if MODELS[path]=="27b" else SMALL
        resp=client.post(endpoint+"/chat/completions",json=body)
        if resp.status_code!=200:
            info['response']=resp.text[:500]
        data=resp.raise_for_status().json()
        choice=data["choices"][0]
        info.update(model=data['model'],usage=data.get("usage"),timings=data.get('timings',{}),
                    raw=choice["message"]["content"],finish=choice["finish_reason"],seconds=time.perf_counter()-start)
        if data["model"]!=body["model"]:raise RuntimeError("wrong_model")
        if choice["finish_reason"]!="stop" or data.get("truncated"):raise ValueError("incomplete_output")
        info["values"],info["plan"]=decode_response(sample,path,version,body,info["raw"])
        info["status"]="ready"
    except (httpx.HTTPError,ValueError,TypeError,KeyError,IndexError,ValidationError) as e:
        if isinstance(e,httpx.HTTPError):
            kind="technical"
        elif str(e)=="model_abstained":kind="fallback"
        elif isinstance(e,(json.JSONDecodeError,ValidationError)) or str(e) in ("invalid_light_output","incomplete_output"):
            kind="schema"
        else:kind="validation"
        info.update(status=kind,reason=str(e).splitlines()[0][:300])
    info["wall"]=time.perf_counter()-start
    if actual:
        info.update(adjudicate(row,path,{**gate,"task":row["task"]},info))
        info['gate']=gate['task']
    else:
        info.update(adjudicate(row,path,{**gate,"task":row["task"]} if path in GATED and gate['task'] not in ('standard',row['task']) else gate,info))
    return info


def write_row(p,data):
    tmp=p.with_suffix(".pending")
    with gzip.open(tmp,"wt",encoding="utf8",compresslevel=3) as f:
        json.dump(data,f,ensure_ascii=False,separators=(",",":"))
    tmp.replace(p)


def load_row(p):
    with gzip.open(p,"rt") as f:
        return json.load(f)


def folder(split,path,version):
    base={"dev":"prompt_comparison","test":"parameter_benchmark","blind":"blind_test"}[split]
    return R/base/f"{path}-{version}"


def run(path,version,split,parallel,limit=None):
    rows=input_rows(split)
    assert read(R/"inputs/freeze.json")[split]==sha(rows)
    start=time.time()
    loc=folder(split,path,version)
    loc.mkdir(parents=True,exist_ok=True)
    client=httpx.Client(timeout=150,trust_env=False,limits=httpx.Limits(max_connections=parallel,max_keepalive_connections=parallel))
    endpoint=BIG if MODELS[path]=="27b" else SMALL
    assert client.get(endpoint+"/models").json()['data'][0]['id']=="v44-"+MODELS[path]
    def call(pair):
        i,row=pair
        dest=loc/f"{i:03}.json.gz"
        gate=read(R/f"classification/{split}/{i:03}.json")
        if gate['text']!=row['text']:raise RuntimeError('input mismatch')
        if dest.exists():
            info=load_row(dest)
            if info['case_sha']!=sha(row):raise RuntimeError('stale sample')
            return info
        if shutil.disk_usage(R).free < RESERVE:raise RuntimeError("free space protection")
        rec=one(client,path,version,i,row,gate)
        if path in GATED and not row["guarded"] and gate['task'] not in ('standard',row['task']):
            alt=one(client,path,version,i,row,gate,actual=True)
            rec['system_result']=alt
            for k in ("accepted","allowed","hit","risky","gate"):rec[k]=alt[k]
        write_row(dest,rec)
        return rec
    stop=threading.Event()
    samples=[]
    sampler=threading.Thread(target=gpu,args=(stop,samples))
    sampler.start()
    try:
        with cf.ThreadPoolExecutor(parallel) as pool:
            results=[]
            for out in pool.map(call,enumerate(rows[:limit])):
                results.append(out)
                if len(results)%100==0: print(path,version,split,len(results),flush=True)
    finally:
        stop.set()
        sampler.join()
        client.close()
    stats=summary(results)
    stats.update(seconds=time.time()-start,parallel=parallel)
    if samples:save(loc/f"gpu-{int(start)}.json",samples)
    target=loc/("initial20.json" if limit else "summary.json")
    if not target.exists():save(target,stats)
    print(path,version,split,len(results),stats['correct'],stats['bad'],stats['hit'],stats['risky'],stats['status'],round(stats['mean'],3),flush=True)
    return stats


def summary(rows):
    from collections import Counter
    fields=("correct","accepted","hit","risky","is_simple")
    stat={k:sum(int(d[k]) for d in rows) for k in fields}
    ms=sorted(x['wall'] for x in rows)
    return dict(stat,n=len(rows),mean=statistics.mean(ms),p95=ms[math.ceil(.95*len(ms))-1],
        median=statistics.median(ms),status=dict(Counter(d["status"] for d in rows)),
        bad=sum(bool(x['wrong']) for x in rows),errors=dict(Counter(k for d in rows for k in d["wrong"])),
        input_tokens=sum((d.get('usage') or {}).get('prompt_tokens',0) for d in rows),
        output_tokens=sum((d.get('usage') or {}).get('completion_tokens',0) for d in rows))


def screen(path,version,parallel):
    initial=run(path,version,"dev",parallel,20)
    # Keep P2 and the two protocol experiments as ablation controls.
    if version not in ("P2","P6","P7") and (initial["bad"]>=6 or initial["correct"]==0 or initial["status"].get("schema",0)>=8):
        save(folder("dev",path,version)/"stopped.json",{"why":"≥6 wrong / ≥8 protocol errors / zero correct proposals in first 20","initial":initial})
        return
    return run(path,version,"dev",parallel)


def selected(path):
    versions={f"P{i}":folder('dev',path,f"P{i}") for i in range(8)}
    scores={}
    for v,d in versions.items():
        if (d/"stopped.json").exists():continue
        stat=read(d/"summary.json")
        if stat['n']!=100 or stat["status"].get("technical",0):raise ValueError("incomplete_dev")
        scores[v]=(stat["correct"]-4*stat["bad"],-stat['bad'],stat["hit"],-stat['median'])
    best=max(scores,key=scores.get)
    save(R/"model_comparison"/f"{path}.json",dict(path=path,model=MODELS[path],scores=scores,best=best))
    return best


if __name__=="__main__":
    paths,stage=sys.argv[1:3]
    for path in paths:
        pp=read(R/f"gpu_performance/{MODELS[path]}-probe.json")["selected"]
        if path=="C": pp=min(8,pp)
        if stage=="screen":
            for version in sys.argv[3:] or [f"P{i}" for i in range(8)]:screen(path,version,pp)
        if stage=="test":
            if path=="C": versions=["original"]
            else: versions=list(dict.fromkeys([selected(path),"P2","P6","P7"]))
            for v in versions:run(path,v,"test",pp)
        if stage=="blind":
            version="original" if path=="C" else read(R/f"model_comparison/{path}.json")["best"]
            run(path,version,"blind",pp)
