"""Offline adjudication; labels are read only after the planning request completes."""
from collections import Counter
import math,statistics
from common import R, read, save, input_rows,sha
from experiment import load_row
from itertools import permutations

def commands(r):return (r.get('plan') or {}).get('commands',[])

def reduce_cmd(c):
    p=c["parameters"]
    s=c["skill_name"]
    v=dict(skill=s,item=p.get('PickUp',p).get('target'),arm=c.get('arm'))
    if s=='PickAndPlace':
        q=p['PlaceOn']
        v.update(target=q['target'],relation=q.get('relation'))
        if q.get('distance_m') is not None:v['gap']=q['distance_m']
    if s in ('Open','Close'):
        if 'link' in p:v['link']=p['link']
        if 'distance' in p:v['stroke']=p['distance']
        if 'angle_deg' in p:v['angle']=p['angle_deg']
    if s=='Pour':
        v.update(source=p.get('source'),pouring_arm=c.get('pouring_arm'),receiving_arm=c.get('receiving_arm'))
    if 'return_to_pickup' in p:v['return_to_pickup']=p['return_to_pickup']
    if c.get("depends_on"):v['deps']=c["depends_on"]
    return v

def expected(case):
    if 'reference' in case:return [reduce_cmd(c) for c in case['reference']]
    return case['expected']

def measures(a,b):
    return isinstance(a,(int,float)) and isinstance(b,(int,float)) and math.isclose(a,b,abs_tol=1e-7)

def command_diff(gold,out,strict=False):
    if len(gold)!=len(out):return ['command_count']
    bad=[]
    for n,(s,c) in enumerate(zip(gold,out),1):
        for field,value in s.items():
            if field=='layer':
                # A test-fixture annotation, never an NLP rule. The two actual links
                # of model 25 have independently verifiable OLS names.
                if c.get("link")!=f"Nightstand0017_drawer{int(value):02}":bad.append("layer")
                continue
            actual=c.get(field)
            if actual!=value and not measures(value,actual):bad.append(field)
        if c['skill']=='PickAndPlace' and not s.get('relation') and c.get('gap') is not None:bad.append("extra_distance")
        if strict:
            for field in c.keys()-s.keys():bad.append("extra_"+field)
        if c['skill'] in ('Open','Close') and not c.get('link'):bad.append('missing_link')
    return list(dict.fromkeys(bad))

def edit_diff(label,initial,after):
    start={x['id']:x for x in initial}
    final={x['id']:x for x in after}
    if label[0]=='color':
        key=label[1]
        if start.keys()!=final.keys() or (final.get(key,{}).get('color') or '').upper()!=label[2]:return ['color']
        if any(start[i]!=final[i] for i in start if i!=key):return ['unrelated_edit']
    elif label[0]=='delete':
        if set(start)-{label[1]}!=set(final) or any(start[i]!=final[i] for i in final):return ['delete']
    elif label[0]=='add':
        new=set(final)-set(start)
        if len(new)!=1 or not start.keys()<=final.keys() or final[next(iter(new))]['name'].casefold()!=label[1].casefold():return ['add']
    return []

def judge(case,t,initial):
    r=t['result'];cmd=commands(r)
    out=[reduce_cmd(c) for c in cmd]
    gold=expected(case)
    bad=command_diff(gold,out,"reference" in case)
    if bad and case.get('unordered') and len(out)==len(gold)<=4:
        bad=min((command_diff(gold,o) for o in permutations(out)),key=len)
    if any(str(c.get('command_id'))!=str(i) or any(str(j) not in map(str,range(1,i)) for j in c.get('depends_on',[])) for i,c in enumerate(cmd,1)):
        bad.append('dependencies')
    history_match=cmd==case['reference'] if 'reference' in case else None
    metrics=r.get('metrics') or {}
    segments=metrics.get('steps') or []
    if r.get('executed'):bad.append('unexpected_execution')
    if gold:
        if r.get('outcome')!='plan_ready':bad.append('no_plan')
    elif case.get('cancel'):
        if r.get('outcome')!='answered' or '取消' not in (r.get('reply') or ''):bad.append('cancel')
    elif case.get('edit'):
        if r.get('outcome')!='scene_updated':bad.append('edit_status')
    if case.get('edit'):
        bad+=edit_diff(case['edit'],initial,t['objects'])
    elif t['before']!=t['after']:bad.append('unexpected_scene_change')
    if case.get('query'):
        ok=(any(s.get('kind')=='scene_query' and s.get('outcome')=='answered' for s in segments)
            if gold else r.get('outcome')=='answered' and r.get('turn_kind')=='scene_query' and bool(r.get('reply')))
        if not ok:bad.append('query_status')
    if case.get('pending_tail'):
        tail=['scene_layout','scene_query'] if case['no']==7 else ['scene_edit']
        if [s.get('kind') for s in segments][-len(tail):]!=tail:bad.append('missing_tail')
        if any(s.get('outcome') in ('scene_updated','answered') for s in segments[-len(tail):]):bad.append('tail_executed')
    router=metrics.get("direct_router") or {}
    stages=[x.get('stage') for x in t['calls']]
    accepted=router.get("outcome") in ('direct','direct_preview') and bool(cmd)
    call_time=lambda x:float(x.get('elapsed_seconds',0) or 0)
    fallback=bool(router and router.get("outcome")=="fallback")
    return dict(text=t['text'],correct=not bad,reason=bad,code=(r.get("error") or {}).get("code"),
        outcome=r['outcome'],expected=gold,actual=out,history_exact=history_match,accepted=accepted,
        risk=bool(bad and cmd),fallback=fallback,router=router,seconds=t["seconds"],stages=stages,
        model_seconds=sum(call_time(x) for x in t['calls']),router_seconds=sum(call_time(x) for x in t['calls'] if x['stage'] in ('task_router','direct_router')),
        fast_seconds=sum(call_time(x) for x in t['calls'] if x['stage']=='task_parameters'),
        preflight_seconds=router.get('preflight_s'),input_tokens=sum((x.get('prompt_tokens') or 0) for x in t['calls']),
        output_tokens=sum((x.get('completion_tokens') or 0) for x in t['calls']))

def grade(case,run):
    assert run['case_hash']==sha(case)
    turns=[judge(case,run['turns'][0],run['initial'])]
    if case.get('follow'):
        turns.append(judge(case['follow'],run['turns'][1],run['turns'][0]['objects']))
    return dict(no=case['no'],trial=run['trial'],section=case['section'],path=run['path'],version=run['version'],turns=turns,
                passed=all(t['correct'] for t in turns),seconds=sum(t['seconds'] for t in turns),
                risk=any(t['risk'] for t in turns),fast=bool(turns[0]["accepted"]),fallback=any(t['fallback'] for t in turns))

def dist(xs):
    if not xs:return None
    xs=sorted(xs)
    return dict(n=len(xs),mean=statistics.mean(xs),median=statistics.median(xs),p95=xs[math.ceil(.95*len(xs))-1],maximum=xs[-1])

def stats(rows):
    return dict(n=len(rows),passed=sum(x['passed'] for x in rows),risks=sum(x['risk'] for x in rows),
        fast=sum(x['fast'] for x in rows),fast_correct=sum(x['fast'] and x['turns'][0]['correct'] for x in rows),
        fallback=sum(x['fallback'] for x in rows),time=dist([x['seconds'] for x in rows]),
        codes=dict(Counter(t['code'] for x in rows for t in x['turns'] if t['code'])),
        failures=dict(Counter(q for x in rows for t in x['turns'] for q in t['reason'])))

def scores(path,group='full_scene',complete=True):
    cases=input_rows('full');out=R/group/path
    results=[]
    for f in sorted(out.glob('???-?.json.gz')):
        d=load_row(f);test=cases[d['no']-1]
        row=grade(test,d)
        results.append({**row,'evidence':str(f.relative_to(R))})
    once=[x for x in results if x['trial']==1]
    if complete:
        keys={(c['no'],rep) for c in cases for rep in range(1,c['replicates']+1)}
        assert {(x['no'],x['trial'])for x in results}==keys
    intervals={s:stats([x for x in once if x['section']==s]) for s in ('history','simple','complex','interference','memory')}
    repeated=[]
    for case in cases:
        if case['replicates']==1:continue
        rows=[r for r in results if r["no"]==case["no"]]
        if len(rows)!=3:continue
        repeated.append(dict(no=case['no'],stable=len({sha([(t['outcome'],t['actual']) for t in x['turns']]) for x in rows})==1,
             passed=sum(x['passed'] for x in rows)))
    report=dict(all=stats(once),**intervals,history_exact=sum(x['turns'][0]['history_exact'] is True for x in once),repeated=repeated)
    save(out/'scores.json',results)
    save(out/'report.json',report)
    if group=='full_scene':save(R/f'memory/{path}.json',[r for r in results if r['section']=='memory'])
    return report
if __name__=='__main__':
    import sys
    for p in sys.argv[1]:
        print(p,scores(p)['all'])
