"""Second pass over complete-chain trials. Read original artifacts, never re-prompt."""
import itertools,sys
from collections import Counter,defaultdict
from statistics import mean
from common import R,sha,read,save,input_rows,MODELS
from experiment import load_row
from full_grade import scores,grade
from metrics44 import dist,ratio
from held import held

def joint(base,other):
    """The two rows have matching case IDs and first attempts."""
    assert {v['no']for v in base}=={v['no']for v in other}
    a={v['no']:v for v in base}
    wins=[j['no'] for j in other if j['passed'] and not a[j['no']]['passed']]
    losses=[j['no'] for j in other if not j['passed'] and a[j['no']]['passed']]
    times=[j['seconds']for j in other]
    reference=[a[j['no']]['seconds']for j in other]
    both=[j for j in other if j['passed'] and a[j['no']]['passed']]
    comparable_ratio=ratio(sum(x['seconds'] for x in both),sum(a[x['no']]['seconds'] for x in both))
    return dict(improved=wins,regressed=losses,overall_reduction=1-sum(times)/sum(reference),both_correct=len(both),
        both_correct_reduction=1-comparable_ratio if comparable_ratio is not None else None,
        paired_delta=dist(y-x for x,y in zip(times,reference,strict=True)))

def stage_reason(result,detail):
    if detail['correct']:return "ok"
    e=result.get('error') or {}
    code=e.get("code") or ""
    if code=='GRASP_RESTORE_FAILED':return "grasp_checkpoint"
    if e.get("category")=="capability" or code=="placement_offset_final_object_anchor_unsupported":return "capability"
    if code.startswith(("gateway","scene_version")):return "scene"
    if code.startswith(("router_","context_")):return "context_route"
    if detail['actual']:return "command_or_prior_step"
    if code:return e.get("stage") or "other"
    return result['outcome']

def analyze(p,partial=False):
    root=R/"full_scene"/p
    cases=input_rows("full");assert sha(cases)==read(R/'inputs/full.freeze.json')['hash']
    expected=read(R/'inputs/verified_grasps.json')['envelopes']
    requests=[];queries=[];all_rows=[];skipped=[]
    traces=Counter()
    for file in sorted(root.glob("???-?.json.gz")):
        x=load_row(file)
        assert x['path']==p
        c=cases[x["no"]-1];ctx=c.get('context',{})
        if held(ctx) and x.get("previous_grasp")!=expected[ctx['cutoff']]['digest']:
            if partial:
                skipped.append(file.name)
                continue
            raise ValueError("archived grasp needed "+file.name)
        item=grade(c,x)
        item.update(subtype=c.get('subtype'),evidence=str(file.relative_to(R)))
        for k,(row,turn) in enumerate(zip(x['turns'],item['turns'],strict=True),1):
            r=row['result'];calls=row['calls'];router=turn["router"]
            assert not r.get("executed") and row['duplicate_reused']
            stages=[a["stage"] for a in calls]
            if (p=='A' and 'direct_router' in stages) or ('task_parameters' in stages and p in 'ABC'):
                raise ValueError('wrong branch')
            id_=(p,item["no"],item["trial"],k)
            if c.get('query') and k==1:
                query_steps=[s for s in (r.get('metrics')or{}).get('steps',[]) if s.get('kind')=='scene_query']
                queries.append(dict(key=list(id_),reply=r.get('reply'),verdict=[s.get('verdict') for s in query_steps],
                                    evidence=item['evidence']))
            for record in calls:
                if 'request_id' in record:
                    check=root/'trace'/record['stage']/(record['request_id']+'.json')
                    traces["present" if check.exists() else "unavailable"]+=1
            fallback=turn['fallback']
            turn.update(error_class=stage_reason(r,turn),error_message=(r.get('error')or{}).get('message'),
                real_stage_count=len(calls),completed_model_count=sum(a.get('status')=='succeeded' for a in calls),
                retried=sum(1 for a in calls if a.get("retry") or a.get("attempt",1)>1),
                ready_command_count=len(turn['actual']),scene_changed=row['after']!=row['before'],
                shortcut_cost=turn['router_seconds']+(router.get('preflight_s',0) if fallback else 0),
                fallback_extra=int(router.get('extra_u',0)) if fallback else 0,
                gate_status=router.get('outcome'),gate_reason=router.get('reason'),
                ask_stage=stages[-1] if stages else None,model_trace_dir=str((root/'trace').relative_to(R)))
            requests.append(dict(path=p,no=item['no'],section=item['section'],trial=item['trial'],turn=k,
                             evidence=item['evidence'],**turn))
        all_rows.append(item)
    if not partial:
        assert len(all_rows)==214 and len(requests)==258
        scores(p)
    base=[x for x in all_rows if x["trial"]==1]
    once=[x for x in requests if x['trial']==1]
    def tab(rows):
        actions=[x for g in rows for x in g['turns']]
        fast=[t for t in actions if t['accepted']]
        fb=[t for t in actions if t["fallback"]]
        safe=[t for t in actions if t['correct']]
        def ids(pred):return [g['no'] for g in rows if pred(g)]
        return dict(n=len(rows),passed=sum(g["passed"] for g in rows),failed=ids(lambda g:not g["passed"]),
            n_turns=len(actions),passed_turns=len(safe),wall=dist(g["seconds"] for g in rows),wall_turn=dist(t["seconds"]for t in actions),
            wall_valid=dist(g["seconds"] for g in rows if g['passed']),turns_with_commands=sum(bool(t['actual']) for t in actions),
            risk=ids(lambda g:g["risk"]),wrong_fast=ids(lambda g:any(t["accepted"] and not t["correct"] for t in g["turns"])),
            fast=len(fast),fast_ok=sum(t["correct"] for t in fast),fast_wall=dist(t["seconds"] for t in fast),
            precision=ratio(sum(t["correct"] for t in fast),len(fast)),effective=ratio(sum(t["correct"] for t in fast),len(actions)),
            code=dict(Counter(t['code']for t in actions if t['code'])),reasons=dict(Counter(t["error_class"] for t in actions if not t['correct'])),
            gate=dict(Counter(t["gate_status"] or "none" for t in actions)),fallback=len(fb),
            reasons_fallback=dict(Counter(t['gate_reason'] or "other" for t in fb)),recovered=sum(t['correct']for t in fb),
            fb_extra_calls=sum(t['fallback_extra'] for t in fb),fb_total=dist(t["seconds"] for t in fb),fb_preflight=dist(t["shortcut_cost"] for t in fb),
            calls=dict(Counter(s for t in actions for s in t['stages'])),input_tokens=dist(t["input_tokens"]for t in actions),
            output_tokens=dist(t['output_tokens']for t in actions),llm=dist(t['model_seconds'] for t in actions))
    stats=dict(all=tab(base),by_group={k:tab([r for r in base if r["section"]==k]) for k in ['history','simple','complex','interference','memory']},
      memory={s:tab([g for g in base if g["subtype"]==s]) for s in ['reference','cancel','revision','fresh','restart']},
      observations=len(requests),traces=dict(traces),invalid_inputs=skipped,history_exact=sum(t["history_exact"] is True for t in once),
      command_discrepancies=[x for x in once if x["risk"]], total_time=sum(x['seconds'] for x in all_rows))
    if not partial:
        save(root/"turns.json",requests)
        save(root/"queries.json",queries)
        save(root/"analysis.json",stats)
    return stats,base

def compare(paths):
    results={};pairs={};cases={}
    for p in paths:
        stats,rows=analyze(p);results[p]=stats
        cases[p]=rows
        print(p,stats['all']['passed'],stats['by_group']['simple']['passed'],stats['all']['fast'],stats['all']['wrong_fast'],stats["traces"])
    if 'B' in paths:
        for p in paths:
            pairs[p]={group:joint([g for g in cases['B'] if group in ('all',g['section'])],
                                   [g for g in cases[p] if group in ('all',g['section'])])
                       for group in ['all','simple','complex','interference','history','memory']}
    save(R/'full_scene/comparison.json',dict(results=results,versus_b=pairs))
if __name__=='__main__':
    if sys.argv[1]=='partial':
        for p in sys.argv[2]:
            stats,rows=analyze(p,True)
            print(p,stats['all']['n'],stats['all']['passed'],stats['all']['wrong_fast'],stats['all']['code'],stats['traces'])
    else:compare(sys.argv[1])

