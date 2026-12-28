"""Offline one-field counterfactual. Does not write into any production or frozen record."""
from collections import Counter
import json,sys,copy
from jsonschema import ValidationError
from common import GATED,R,read,save,input_rows,sha
from experiment import folder,load_row,decode_response,grade,_unique_fields
from metrics44 import _auth
from module_report import num,pct,table,save_doc
DEST=R/'semantic_slots'/'description'
def adjust(output,v):
    """No source-text parsing. Only explicit ordinary relation mode is eligible."""
    x=copy.deepcopy(output)
    if not isinstance(x,dict) or x.get('status','ready')!='ready' or x.get('task','PickAndPlace')!='PickAndPlace':
        return None
    if v in ('P6','P7'):
        w=x.get('placement')
        if not isinstance(w,dict) or w.get('mode')!='relation' or w.get("description") is None:return None
        orig=w['description']
        w['description']=None
    else:
        mode,key=('m','desc') if v in ('P0','P1','P3') else ('placement_mode','placement_description')
        if x.get(mode)!='relation' or key not in x:return None
        orig=x.pop(key)
    return x,orig
def trial(c,r,p,v,task):
    prev=r.get('values')
    before=prev is not None and not grade(c,prev)
    ready=dict(before=before,after=before,changed=False,admitted=prev is not None,
         formerly=prev is not None,wrong=grade(c,prev),problem=r.get('reason'))
    if r.get('finish')!='stop' or task not in (None,'PickAndPlace'):return ready
    try:raw=json.loads(r['raw'],object_pairs_hook=_unique_fields)
    except (ValueError,TypeError):return ready
    edited=adjust(raw,v)
    if edited is None:return ready
    patched,desc=edited
    assert prev is None, (p,v,c['text'],r)
    sample={**c,'task':task} if task else c
    why=None;vals=None
    try:
        vals,_=decode_response(sample,p,v,r['body'],json.dumps(patched,ensure_ascii=False))
    except (ValueError,KeyError,ValidationError,TypeError,IndexError) as e:
        why='schema' if isinstance(e,ValidationError) else str(e).splitlines()[0][:95]
    error=grade(c,vals)
    return dict(before=before,after=vals is not None and not error,changed=True,admitted=vals is not None,
        formerly=False,wrong=error,problem=why,original_problem=r.get('reason'),description=desc,original=raw,normalized=vals)
def tally(rows,which):
    v=[r[which]for r in rows]
    touched=[r for r in v if r and r['changed']]
    return dict(n=len(rows),asked=sum(r is not None for r in v),changed=len(touched),
        before=sum(bool(r and r['before'])for r in v),after=sum(bool(r and r['after']) for r in v),
        accepted_before=sum(bool(r and r['formerly'])for r in v),accepted_after=sum(bool(r and r['admitted'])for r in v),
        rescued=sum(r['after'] for r in touched),new_wrong=sum(r['admitted']and not r['after'] for r in touched),
        auth_new_wrong=sum(bool(x[which] and x[which]['changed'] and x[which]['admitted'] and not x[which]["after"] and x["authorized"])for x in rows),
        still_rejected=Counter(r['problem']for r in touched if not r['admitted']),
        error_types=Counter(k for r in touched for k in r['wrong']))
def measure(split,p,v):
    base=folder(split,p,v)
    tagged=input_rows(split);freeze=read(R/'inputs/freeze.json')
    assert sha(tagged)==freeze[split]
    rows=[]
    for file in sorted(base.glob('???.json.gz')):
        a=load_row(file);i=a['idx'];c=tagged[i]
        assert sha(c)==a['case_sha'] and a['version']==v and a['path']==p
        oracle=trial(c,a,p,v,c['task']if p in GATED else None)
        observed=None
        if a['allowed']:
            observed=oracle
            if "system_result" in a:
                b=a["system_result"]
                observed=trial(c,b,p,v,a['gate'])
        expected=c['expected'] or {}
        group=expected.get('m','other' if expected else 'negative')
        r=dict(idx=i,text=c['text'],kind=group,group=c['group'],is_simple=bool(expected),evidence=str(file.relative_to(R)),expected=expected,
            authorized=_auth(c),gate=a.get("gate"),independent=oracle,system=observed)
        assert a['correct']==oracle['before'] and a['hit']==bool(observed and observed['before'])
        assert a['accepted']==bool(observed and observed['formerly'])
        rows.append(r)
    out={name:{k:tally(xs,k)for k in ['independent','system']}for name,xs in [
        ('ordinary',[x for x in rows if x['kind']=='relation']),('visual',[x for x in rows if x['kind']=='visual']),
        ('positive',[x for x in rows if x['is_simple']]),('negative',[x for x in rows if not x['is_simple']]),('all',rows)]}
    assert rows
    changed=[x for x in rows if x["independent"]['changed'] or (x['system']and x['system']['changed'])]
    save(DEST/f'{split}-{p}-{v}.json',dict(summary=out,changes=changed))
    return out
def run():
    total={}
    for split in ('test','blind','dev'):
        total[split]={}
        for path in 'FGDEHI':
            best=read(R/f'model_comparison/{path}.json')['best']
            versions={'dev':[f'P{n}'for n in range(8)],'test':list(dict.fromkeys([best,'P2','P6','P7'])),'blind':[best]}[split]
            for v in versions:
                z=measure(split,path,v);total[split][path+v]=z
                o=z['ordinary']['independent'];ad=z['all']['system'];t=z['positive']['independent']
                print(split,path+v,'ordinary',o['n'],o['changed'],o['before'],o['after'],'oracle',t['before'],t['after'],
                      'system',ad['before'],ad['after'],'new risk',ad['new_wrong'],ad['auth_new_wrong'],flush=True)
    save(DEST/'summary.json',total)
if __name__=="__main__":run()

