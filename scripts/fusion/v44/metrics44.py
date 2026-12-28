"""Scores follow the frozen task-level join, and keep model vs. system denominators separate."""
from collections import Counter,defaultdict
import math,statistics,itertools,sys
from common import R,GATED,MODELS,read,save,input_rows,sha
from experiment import folder,load_row
from robot_agent_brain.models.fusion_router import protect_actions,RouteError
from robot_agent_brain.contracts.decomposition import SubtaskKind

TYPES={0:'单物体抓取',1:'普通抓放',2:'方位及距离',3:'颜色选实例',4:'指定手臂',5:'机构及开合',6:'复杂任务',7:'编辑布局查询',8:'单点放置',9:'多物体布局',10:'上下文',
       'pick':'抓取','place':'抓放','open':'开合','unresolved':'歧义或前置条件','multiple':'复合操作','context':'依赖上下文','other':'跨域及其他','motion_unsupported':'需要额外运动技能'}
LABELS={'A':'V4 完整链路','B':'V4.1 二分类','C':'27B 原提示词直选','D':'27B + JEV','E':'27B 精简直选','F':'4B + JEV','G':'9B + JEV','H':'Gemma 直选','I':'Gemma + JEV'}
def ratio(a,b):return a/b if b else None

def interval(k,n):
    # Wilson 95% interval. Descriptive: repeated instruction families are not IID.
    if n==0:return None
    p=k/n;z=1.9599639845
    c=(p+z*z/(2*n))/(1+z*z/n)
    off=z*(p*(1-p)/n+z*z/(4*n*n))**.5/(1+z*z/n)
    return [max(0,c-off),min(1,c+off)]

def dist(xs):
    xs=sorted([v for v in xs if isinstance(v,(float,int))])
    if not xs:return None
    return dict(n=len(xs),mean=statistics.mean(xs),median=statistics.median(xs),
                p95=xs[math.ceil(.95*len(xs))-1],maximum=xs[-1])

def _auth(c):
    try:protect_actions([c['text']],[SubtaskKind.ROBOT_TASK]);return True
    except RouteError:return False

def policy_alt(c,actual):
    # Secondary scoring only. ID sets were read from pre-turn photos/scenes.
    # No predicted attribute or final status is changed.
    allow={
        "E5":("PickAndPlace",{22,29},{21,26},"on"),
        "E46":("PickAndPlace",{1,4},{19},"inside"),
        "W332":("PickAndPlace",{13,24},{10},"inside"),
        "E16":("PickUp",{1,29},{None},None)
    }.get(c.get('history_key'))
    if not allow:return None
    t,s,d,r=allow
    return bool(actual and actual['task']==t and actual.get('s') in s and actual.get('d') in d and actual.get('r')==r
        and (not r or actual.get('m')=='relation') and not any(k in actual for k in ('distance_m','angle_deg','layer')))

def join(split,path,v):
    root=folder(split,path,v)
    data=input_rows(split)
    results=[]
    limited=(root/'stopped.json').exists()
    if limited: data=data[:20]
    for i,c in enumerate(data):
        f=root/f'{i:03}.json.gz';r=load_row(f);log=read(R/f"classification/{split}/{i:03}.json")
        assert r['idx']==i and r['case_sha']==sha(c) and log["text"]==c["text"]
        a=r.get("system_result",r)
        pre=bool(c['expected']); accepted=r["accepted"];ok=r["hit"];bad=r['risky']
        assert int(accepted)==int(ok)+int(bad)
        alt=policy_alt(c,a.get("values"))
        status=('memory' if c['guarded'] else 'jev_standard' if path in GATED and r["gate"]=='standard'
            else a['status'])
        results.append(dict(split=split,idx=i,path=path,version=v,group=TYPES[c['group']],is_simple=pre,group_id=c['group'],
            text=c['text'],task=c['task'] if pre else 'standard',gate=r['gate'],guarded=c['guarded'],passed_auth=_auth(c),
            proposed=bool(r.get('values')),correct=r['correct'],oracle_wrong=r['wrong'],raw_status=r['status'],
            accepted=accepted,hit=ok,risky=bad,wrong=a['wrong'] if accepted else [],status=status,
            params=a.get("values") if r['allowed'] else None,raw_params=r.get('values'),
            reason=a.get('reason') if r['allowed'] else status,alternate=alt,
            wall=a.get('wall') if r['allowed'] else None,raw_wall=r['wall'],
            gate_seconds=log["log"]['elapsed_seconds'] if path in GATED and not c['guarded'] else None,
            timings=a.get('timings') or {},usage=a.get('usage') or {},
            inference=r['allowed'],extra_comparison='system_result' in r,
            evidence=str(f.relative_to(R)),semantic_key=c.get('history_key')))
    return results

def tally(rows):
    simple=sum(d['is_simple'] for d in rows)
    accepted=sum(d["accepted"] for d in rows); correct=sum(d['hit'] for d in rows)
    raw=sum(d["correct"] for d in rows)
    bad=accepted-correct
    post=[d for d in rows if d['accepted'] and d["passed_auth"]]
    lax=[d for d in rows if d['accepted'] and d.get('alternate') is True]
    n=len(rows)
    return dict(n=n,simple=simple,accepted=accepted,correct=correct,rejected=n-accepted,wrong=bad,
        incorrect_parameters=sum(d['risky'] and d['is_simple'] for d in rows),
        incorrectly_simplified=sum(d['risky'] and not d['is_simple'] for d in rows),
        outside_domain=sum(d['risky'] and d['group_id'] in (7,'other') for d in rows),
        semantic_success=ratio(correct,accepted),hit=ratio(correct,simple),abstention=ratio(n-accepted,n),
        selection_interval=interval(correct,accepted),coverage_interval=interval(correct,simple),
        oracle_correct=raw,oracle_accuracy=ratio(raw,simple),oracle_bad=sum(d['proposed'] and d['is_simple'] and not d['correct'] for d in rows),
        oracle_abstain=simple-sum(d['proposed'] and d['is_simple'] for d in rows),
        raw_protocol=dict(Counter(d["raw_status"] for d in rows)),breakdown=dict(Counter(d['status'] for d in rows)),
        reasons=dict(Counter(k for d in rows for k in d['wrong'])),
        technical=sum(d['status']=='technical' for d in rows),
        authorized=len(post),authorized_correct=sum(d['hit'] for d in post),authorized_wrong=sum(d['risky'] for d in post),
        post_action_rejected=[d['idx'] for d in rows if d['accepted'] and not d["passed_auth"]],
        relaxed_hits=correct+len(lax),relaxed_simple=simple+sum(d.get('alternate') is not None for d in rows),
        relaxed_selection=ratio(correct+len(lax),accepted),relaxed_coverage=ratio(correct+len(lax),simple+sum(d.get('alternate') is not None for d in rows)),
        any_member_recovered=[d["idx"] for d in lax],inference_count=sum(d['inference'] for d in rows),
        wall_batched=dist(d['wall'] for d in rows if d['inference']),
        generation=dist(d['timings'].get('predicted_per_second') for d in rows if d['inference']),
        generation_tokens=dist(d['usage'].get('completion_tokens') for d in rows if d['inference']),
        prompt_tokens=dist(d['usage'].get('prompt_tokens') for d in rows if d['inference']),
        cache_tokens=dist(d['timings'].get('cache_n') for d in rows if d['inference']))

def route_stats(split):
    records=[]
    for i,c in enumerate(input_rows(split)):
        event=read(R/f'classification/{split}/{i:03}.json')
        log=event['log']
        gold=c['task'] if c['expected'] else 'standard'
        task=event['task']
        reason=('match' if task==gold else 'action_authorization' if log['task']!=task else 'wrong_class' if log['raw_task']!=gold else 'task_margin' if log['margin']<.20
                else 'not_robot' if log['domain']!='robot_task' else 'domain_margin')
        records.append(dict(idx=i,text=c['text'],category=TYPES[c['group']],expected=gold,pred=task,reason=reason,
            pre_auth=log['task'],raw=log['raw_task'],task_margin=log['margin'],domain=log['domain'],domain_margin=log['domain_margin'],
            reused='reuse' in event,seconds=log['elapsed_seconds'],guarded=c['guarded']))
    pos=[r for r in records if r['expected']!='standard']
    def measure(m,d):
        gated=lambda r:r['raw'] if r['task_margin']>=m and r['domain']=='robot_task' and r['domain_margin']>=d else 'standard'
        return dict(margin=m,domain=d,any_hit=sum(gated(r)==r['expected'] for r in pos),
                 erroneous=sum(gated(r)!='standard' and gated(r)!=r['expected'] for r in records),
                 domain_errors=sum(gated(r)!='standard' and r['category']=='编辑布局查询' for r in records))
    cross=Counter((r["expected"],r["pred"]) for r in records)
    total=len(records);hit=sum(x['pred']==x['expected'] for x in pos)
    res=dict(n=total,unique=len({x['text'] for x in records}),simple=len(pos),hit=hit,
        pre_authorization_hit=sum(x['pre_auth']==x['expected'] for x in pos),errors=dict(Counter(x['reason'] for x in pos if x['reason']!='match')),correct=sum(r["pred"]==r["expected"] for r in records),
        wrong=sum(x['pred']!='standard' and x['expected']!=x['pred'] for x in records),
        confusion=[dict(expected=k[0],actual=k[1],n=v) for k,v in sorted(cross.items())],
        distribution=dist(x['seconds'] for x in records if not x['reused']),
        sensitivity_pre_auth=[measure(m,d) for m,d in itertools.product((0,.05,.1,.15,.2,.25),(.0,.15,.3))])
    save(R/f"classification/{split}-evaluation.json",dict(records=records,**res))
    return res

def slot_stats(path,subset):
    vals={}
    for version,rows in subset.items():
        out={}
        for k in ("s","d","r","arm","distance_m","layer","m"):
            relevant=[d for d in rows if k in (input_rows_cached[d["idx"]]["expected"] or {})]
            passed=[d for d in relevant if d["proposed"]]
            good=sum(k not in d['oracle_wrong'] for d in passed)
            out[k]=dict(n=len(relevant),eligible=len(passed),correct=good,wrong=len(passed)-good,withheld=len(relevant)-len(passed))
        vals[version]=out
    return vals

input_rows_cached=input_rows('test')
def compare(paths):
    metrics=dict(classification={s:route_stats(s) for s in ('dev','test','blind')},paths={})
    for path in paths:
        best=read(R/f'model_comparison/{path}.json')['best'] if path!='C' else 'original'
        entries=metrics["paths"][path]=dict(name=LABELS[path],best=best)
        variants={} if path=='C' else {f'P{i}':tally(join("dev",path,f"P{i}")) for i in range(8)}
        entries["dev"]=variants
        chosen=["original"] if path=='C' else list(dict.fromkeys([best,'P2','P6','P7']))
        samples={v:join("test",path,v) for v in chosen}
        results=entries['test']={}
        for v,rows in samples.items():
            results[v]=tally(rows)
            results[v]["groups"]={g:tally([r for r in rows if r['group']==g]) for g in sorted({r['group'] for r in rows})}
            save(R/f'parameter_benchmark/{path}-{v}/scored.json',rows)
        slots=slot_stats(path,samples)
        save(R/f'semantic_slots/{path}.json',slots)
        entries["slots"]=slots
        blind=join('blind',path,best)
        save(R/f'blind_test/{path}-{best}/scored.json',blind)
        entries['blind']=tally(blind)
        save(R/f'model_comparison/{path}-scores.json',entries)
        print(path,best,[(r['correct'],r['accepted']) for r in [results[best],entries['blind']]])
    save(R/'model_comparison'/('summary-'+paths+'.json'),metrics)
    return metrics
if __name__=='__main__': compare(sys.argv[1])
