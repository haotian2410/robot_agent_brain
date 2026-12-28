"""Diagnostic playback of full-turn responses where the only first rejection was description.

For a closed-loop follow-up, only reuse subsequent messages when they hash-match
recorded prompts. No HTTP calls to generative models and no controller.
"""
from collections import Counter
import copy,sys,uuid
from unittest.mock import patch
import slots
from common import R,read,save,input_rows,sha
from full import Runner,version
from full_grade import grade
from experiment import load_row
from description44 import DEST,adjust
from overhead import inject,refresh_vectors

def revised(r,path,case,original,target):
    root=R/f"full_scene/{path}"
    events=[]
    for t in original['turns']:
        events.extend(read(root/'trace'/c['stage']/(c['request_id']+'.json'))for c in t["calls"])
    vec=refresh_vectors(events,R/'gpu_performance/overhead')
    trigger=0
    for seq,d in enumerate(events):
        if d['call']['stage']=='task_parameters' and d['call'].get('reason')=='relation_residual':
            trigger+=1
    with inject(events,allow_shorter=True) as sent:
        replay=r.one(case)
    before=grade(case,original)
    after=grade(case,replay)
    assert not any(z['result'].get('executed') for z in replay['turns'])
    assert trigger or any(t["router"].get("reason")=='relation_residual'for t in before['turns'])
    trace=dict(path=path,no=case["no"],source=case['scene_hash'],case=sha(case),version=version(path),base=before,replay=after,
               changes=trigger,embedding=vec,seen=sent,total=len(events))
    save(target,trace)
    return trace

def run(path,partial):
    base=R/f'full_scene/{path}'
    out=DEST/'service'/path
    out.mkdir(parents=True,exist_ok=True)
    labels=input_rows('full')
    if not partial:assert len(list(base.glob('???-1.json.gz')))==180
    rows=[]
    extract0=slots.extract
    def recover(text,task,objects,arms,v,schema,data):
        normalized=adjust(data,v)
        return extract0(text,task,objects,arms,v,schema,normalized[0] if normalized is not None else data)
    runner=None
    with patch.object(slots,"extract",recover):
        for src in sorted(base.glob('???-1.json.gz')):
            d=load_row(src)
            if not any(((t["result"].get("metrics")or{}).get('direct_router') or {}).get('reason')=='relation_residual'for t in d['turns']):continue
            n=d['no'];c=labels[n-1]
            target=out/f"{n:03}.json"
            if target.exists():
                trace=read(target)
                assert trace['case']==sha(c) and trace['version']==version(path)
            else:
                if runner is None:runner=Runner(R/'runtime'/'desc-replay'/(path+'-'+uuid.uuid4().hex),path)
                trace=revised(runner,path,c,d,target)
            t=trace['replay']
            first=next(i for i,z in enumerate(trace['base']['turns'])if z["router"].get("reason")=="relation_residual")
            stage=t["turns"][first]
            rows.append(dict(n=n,previous=trace['base']['passed'],after=t['passed'],risk=t['risk'],
                        shortcut=stage['accepted'],reason=stage['router'].get('reason'),text=stage['text'],evidence=str(target.relative_to(R))))
            print(path,n,t["passed"],stage['accepted'],stage["router"].get('reason'),flush=True)
    return dict(affected=len(rows),fast=sum(t['shortcut'] for t in rows),
                correct_fast=sum(t["shortcut"] and t["after"] for t in rows),
                new_errors=[t['n']for t in rows if t["previous"] and not t["after"]],
                risks=[t["n"]for t in rows if t["risk"]],rows=rows)
if __name__=='__main__':
    partial=len(sys.argv)>2
    info={p:run(p,partial)for p in sys.argv[1]}
    if not partial:
        assert set(sys.argv[1])==set('DEFGHI')
        save(DEST/'service/summary.json',info)

