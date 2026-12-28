"""Statistical supplements to V4.4. Never execute a plan or change the frozen grades."""
from collections import Counter,defaultdict
from statistics import mean
from common import *
from metrics44 import tally,ratio,dist,route_stats
from experiment import load_row
from blind import canon
import sys

def summarize_split(rows):
    z=tally(rows)
    return {k:z[k] for k in ('n','simple','correct','wrong','accepted','hit','semantic_success','oracle_correct','oracle_accuracy','authorized_wrong','authorized_correct','incorrectly_simplified','incorrect_parameters','technical')}

def module_stats():
    rows=read(R/'model_comparison/summary-CDEFGHI.json')
    result={}
    for p,s in rows["paths"].items():
        r={}
        for v,stats in s['test'].items():
            data=read(R/f'parameter_benchmark/{p}-{v}/scored.json')
            cases=defaultdict(list)
            for t in data:cases[canon(t["text"])].append(t)
            positives=[arr for arr in cases.values() if arr[0]['is_simple']]
            assert all(len({t['is_simple'] for t in arr})==1 for arr in cases.values())
            full=sum(all(z['hit'] for z in arr)for arr in positives)
            macro=mean(mean(t["hit"]for t in arr)for arr in positives)
            lang={k:summarize_split([x for x in data if x['text'].isascii()==en])for k,en in (('en',True),('zh',False))}
            raw_positives=Counter()
            raw_negatives=Counter()
            for t in data:
                cl=raw_positives if t['is_simple'] else raw_negatives
                if t["guarded"]:label="state_check"
                elif t["gate"]=="standard":label="jev_or_auth"
                elif t['accepted']:
                    label="correct" if t['hit'] else ("wrong" if t["passed_auth"] else "auth_veto")
                else:label=t["status"]
                cl[label]+=1
            post=[t for t in data if t['hit'] and t["passed_auth"]]
            r[v]=dict(all=summarize_split(data),language=lang,
                     unique=len(cases),positive_texts=len(positives),positive_macro_hit=macro,
                     correct_on_all_variations=full,any_risk_texts=sum(any(r['risky'] for r in arr)for arr in cases.values()),
                     positive_flow=raw_positives,negative_flow=raw_negatives,
                     confirmed_after_authorization=len(post),full_body=sum(d["extra_comparison"] for d in data),
                     simple_nonvisual=summarize_split([t for t in data if t["is_simple"] and t['group_id']!=8]))
        result[p]=r
    save(R/'parameter_benchmark/selection_analysis.json',result)
    classify={}
    report=read(R/'classification/test-evaluation.json')
    for name,rows in [('all',report['records']),('zh',[t for t in report['records'] if not t["text"].isascii()]),
                      ('en',[t for t in report['records']if t["text"].isascii()])]:
        y=[t for t in rows if t['expected']!='standard']
        z=[t for t in rows if t['expected']=='standard']
        classify[name]=dict(n=len(rows),positive=len(y),negative=len(z),raw_task_hit=sum(t['raw']==t['expected'] for t in y),
          post_auth_hit=sum(t['pred']==t['expected'] for t in y),negative_accepted=sum(t['pred']!='standard' for t in z),
          blocked=Counter(t['reason'] for t in y if t['expected']!=t['pred']),guarded=sum(t['guarded']for t in z),
          classes={key:dict(n=len(g),hit=sum(t['pred']==key for t in g)) for key in sorted(set(t['expected']for t in y))
                  for g in [[t for t in y if t['expected']==key]]})
    save(R/'classification/languages.json',classify)
    return result

def full_stats(path):
    scores=read(R/f'full_scene/{path}/scores.json')
    turns=read(R/f'full_scene/{path}/turns.json')
    section=defaultdict(list)
    for r in turns:
        if r['trial']==1:
            section[r['section']].append(r)
            section['all'].append(r)
    stats={};risks=[]
    for k,data in section.items():
        counters=defaultdict(list);by_name=defaultdict(list);fanout=Counter()
        large=[];side=[];short=[]
        for t in data:
            record=load_row(R/t['evidence'])
            assert record['no']==t['no']
            src=record['turns'][t['turn']-1]
            calls=src['calls']
            for c in calls:
                by_name[c['stage']].append(c)
            route=t['gate_status'] or "full"
            counters[route].append(t)
            if k=='all' and not t['correct']:
                logs=[]
                for seq,c in enumerate(calls):
                    if c['stage'] not in ('task_understanding','task_parameters','context_decomposition','skill_planning'):continue
                    f=R/f"full_scene/{path}/trace"/c['stage']/(c.get('request_id','_')+'.json')
                    if not f.is_file():continue
                    original=read(f)
                    logs.append(dict(order=seq+1,stage=c['stage'],response=original.get("response"),trace=str(f.relative_to(R))))
                risks.append(dict(path=path,case=t['no'],turn=t['turn'],section=t['section'],text=t['text'],code=t['code'],
                   outcome=t["outcome"],gate=t["router"],reason=t["reason"],command_risk=t["risk"],expected=t["expected"],
                   actual=t["actual"],evidence=t["evidence"],responses=logs))
            n_big=sum(c['stage'] not in ('direct_router','decision_router','task_router','route_classification','fusion_router') and not (
                c['stage']=='task_parameters' and path in "FGHI") for c in calls)
            large.append(n_big)
            side.append(sum(c['stage']=='task_parameters' and path in "FGHI" for c in calls))
            short.append(sum(c['stage'] in ('direct_router','decision_router','task_router') for c in calls))
            fanout[n_big]+=1
        def latency(v):
            return dict(n=len(v),wall=dist(t['seconds'] for t in v),model_seconds=dist(t['model_seconds'] for t in v),
                nonmodel_seconds=dist(t['seconds']-t['model_seconds'] for t in v),
                valid=dist(t['seconds']for t in v if t['correct']),
                preflight=dist(t['preflight_seconds']for t in v),semantic=sum(t['correct'] for t in v),commands=sum(bool(t['actual'])for t in v))
        measured={name:dict(n=len(z),elapsed=dist(c.get("elapsed_seconds")for c in z),success=sum(c.get("status")=="succeeded"for c in z),prompt=dist(c.get('prompt_tokens')for c in z),
            generation=dist(c.get("completion_tokens") for c in z)) for name,z in by_name.items()}
        stats[k]=dict(n=len(data),large_calls=sum(large),small_calls=sum(side),jev_calls=sum(short),fanout=fanout,metrics=latency(data),
                 stages=measured,gate={name:latency(z) for name,z in counters.items()},
                 fast_success=latency([t for t in data if t['correct'] and t['accepted']]),
                 no_llm=sum(x+y==0 for x,y in zip(large,side)))
    save(R/f"full_scene/{path}/adjudication.json",risks)
    return stats,risks
def full():
    aggregates={};risks=[]
    for p in "ABCDEFGHI":
        stats,e=full_stats(p)
        aggregates[p]=stats;risks.extend(e)
    save(R/'full_scene/service_time.json',aggregates)
    save(R/'full_scene/command_errors.json',[r for r in risks if r["command_risk"]])
    return aggregates
if __name__=='__main__':
    if "module" in sys.argv:module_stats()
    if "full" in sys.argv:full()
    if "field" in sys.argv:route_stats('web_extra')

