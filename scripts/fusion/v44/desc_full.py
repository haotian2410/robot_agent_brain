"""Check the 4B proposal on the twelve affected full scenes. No dispatch.

This intentionally selects an error subset. Latencies and accuracy are not
representative of the full population and never replace the primary trials.
"""
import sys,copy
from contextlib import nullcontext
from unittest.mock import patch
from collections import Counter
import slots
from common import R,read,save,sha,input_rows
from experiment import load_row
from description44 import DEST
from typed44 import typed
from full import run
from full_grade import grade
from metrics44 import dist

SUB=DEST/'4b-scenes'
original=slots.prompt
def typed_prompt(*args,**kw):
    result=original(*args,**kw)
    spec=result['response_format']['json_schema']
    spec['schema']=typed(spec['schema'])
    return result

def lock():
    affected=[t for t in read(R/'full_scene/F/turns.json')if t['trial']==1 and t['gate_reason']=='relation_residual']
    manifest=dict(cases=[t['no']for t in affected],matrix=sha(input_rows('full')),control='original P7 and offline description=null',
                  trial='P7 typed, P6, P6 typed. Re-run through the planning service with the original Scene and classifier.',
                  note='Post-hoc on 12 4B original rejections. Not a held-out benchmark. Dispatch disabled.')
    assert len(set(manifest['cases']))==12==len(affected)
    fp=SUB/'frozen.json'
    if fp.exists():assert read(fp)==manifest
    else:save(fp,manifest)
    return [input_rows("full")[q-1] for q in manifest['cases']]

def compact(row):
    r=row['turns'][0]
    return dict(ready=r['accepted'],right=r['correct'],error=r['reason'],fallback=r['fallback'],router=r['router'].get('reason'),actual=r['actual'])
def check():
    cases=lock()
    results=[]
    for c in cases:
        n=c['no']
        orig=read(DEST/f"service/F/{n:03}.json")
        status=dict(no=n,text=c['text'],original=compact(orig['base']),blank=compact(orig['replay']))
        for name in ["P7-typed","P6-default","P6-typed"]:
            detail=SUB/name/'F'/f'{n:03}-1.json.gz'
            x=load_row(detail)
            assert x['version']==name.split("-")[0]
            assert not x['turns'][0]['result'].get('executed')
            z=grade(c,x)
            status[name]=compact(z)
            status[name]['evidence']=str(detail.relative_to(R))
        results.append(status)
    aggregate={}
    for name in ["original","blank","P7-typed","P6-default","P6-typed"]:
        subset=[t[name]for t in results]
        aggregate[name]=dict(n=len(subset),direct=sum(t['ready']for t in subset),right_direct=sum(t['ready']and t['right']for t in subset),
                wrong_direct=sum(t['ready']and not t['right']for t in subset),final_correct=sum(t['right']for t in subset),
                reasons=Counter(t['router'] for t in subset if t.get('router')))
    save(SUB/'summary.json',dict(metrics=aggregate,cases=results))
    print(aggregate)
def run_affected():
    cases=lock()
    for name in ["P7-typed","P6-default","P6-typed"]:
        v,s=name.split('-')
        with patch.object(slots,'prompt',typed_prompt) if s=='typed' else nullcontext():
            run('F',cases,str((SUB/name).relative_to(R)),v,False)
    check()

if __name__=='__main__':
    if 'freeze' in sys.argv:lock()
    elif 'check' in sys.argv:check()
    else:run_affected()

