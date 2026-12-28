"""Sealed A and B controls. One request at a time, alternating order by case."""
from paths46 import B, C, ROOT, read, lines, digest, save
from service46 import Lab
from route46 import SkipCD, Heads
import argparse
import time
import traceback

def valid(path, key):
    if not path.exists():return False
    item=read(path)
    if item["key"]!=key or digest(item["record"])!=item["sha"]:
        raise RuntimeError("different experiment "+str(path))
    return True

def run(limit,shard,total):
    heads=Heads(C/'domain-paired.npz')
    labs={v:Lab(ROOT/'controls'/v/f"worker-{shard}",domain=B/"heads/domain.npz" if v=="A" else C/"domain-paired.npz") for v in ["A","B"]}
    cases=lines(ROOT/'inputs'/'edits.jsonl')
    for j,row in enumerate(cases[:limit]):
        if j%total!=shard:continue
        scene=read(ROOT/"inputs/scenes"/(row["scene"]+".json"))
        for v in ('AB' if j%2==0 else 'BA'):
            path=ROOT/"controls"/v/"records"/(row["id"]+".json")
            key=digest([v,row['text'],scene,heads.domain.sha if v=="B" else heads.baseline.sha])
            if valid(path,key):continue
            lab=labs[v]
            lab.start(scene)
            hook=SkipCD(heads) if v=="B" else None
            r=lab.turn(row["text"],hook=hook,retry=True)
            if hook:r["route"]=hook.trace
            r["id"]=row["id"]
            save(path,dict(key=key,record=r,sha=digest(r)))
            print(j+1,v,r['ms'],len(r['model_calls']),r['result'].get("run_status"),flush=True)
            if any(x.get("status")=="failed" and "timeout" in str(x).lower()
                   for x in r["result"].get("metrics",{}).get("model_call_details",[])):
                raise RuntimeError("provider timeout; check model capacity")
            # Session data have been persisted by the application.
            lab.svc.app.sessions.pop(lab.sid,None)
    for lab in labs.values():lab.close()

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--limit",type=int,default=220)
    p.add_argument("--shard",type=int,default=0)
    p.add_argument("--total",type=int,default=1)
    args=p.parse_args()
    run(args.limit,args.shard,args.total)

