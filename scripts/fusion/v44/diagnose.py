"""Secondary diagnostics use no generation, never change the frozen answers."""
from collections import Counter,defaultdict
import itertools,json
from common import R,read,save,sha,input_rows,GATED
from metrics44 import interval,dist,ratio
from experiment import load_row
FIELDS=('s','d','r','m','distance_m','layer','arm')
def detail(d):
    log=load_row(R/d['evidence'])
    if not d["proposed"]:
        r=log.get('reason') or log.get('status')
        if r.startswith("{") or len(r)>70:r=log.get("status")
        return r
    return 'ok' if d['correct'] else 'wrong.'+','.join(d['oracle_wrong'])

def field_counts(rows,cases,filtered=False):
    counts=defaultdict(Counter)
    for d in rows:
        gold=cases[d["idx"]]["expected"]
        if not gold:continue
        seen=d["params"] if filtered else d["raw_params"]
        mistakes=d["wrong"] if filtered else d["oracle_wrong"]
        for f,v in gold.items():
            label=f
            for f1 in (label,f"{label}={v}"):
                unit=counts[f1]
                unit["n"]+=1
                if not seen:
                    unit["no_output"]+=1
                elif f in mistakes:
                    unit["wrong"]+=1
                else:unit['matched']+=1
    return {k:dict(n=v['n'],matched=v['matched'],wrong=v['wrong'],no_output=v['no_output']) for k,v in counts.items()}

def admission(rows,cases):
    # Disjoint reasons. "gate" is the model route after the same authorization
    # already applied by the production Task head. No inference of a final action.
    pos=Counter()
    neg=Counter()
    failures=[]
    ambiguous=Counter()
    auth=Counter()
    for d in rows:
        c=cases[d['idx']]
        if d["guarded"]:outcome="memory"
        elif d["gate"]=="standard":outcome="route"
        elif d["accepted"]:
            if d['hit']:outcome="correct"
            else:
                outcome="wrong_params" if d['is_simple'] else "unsafe"
                ambiguous['any_member']+=bool(d['alternate'])
                failures.append(dict(idx=d['idx'],text=d['text'],want=c.get('expected'),category=d["group"],
                    actual=d['params'],reason=d['wrong'],auth=d['passed_auth'],optional_member=d['alternate'],
                    evidence=d['evidence']))
        else:outcome=d['status']
        (pos if d['is_simple'] else neg)[outcome]+=1
        if d['accepted']:auth['correct' if d['hit'] and d['passed_auth'] else
            ('veto_correct' if d['hit'] else 'unexpected' if d['passed_auth'] else 'veto_unexpected')]+=1
    return dict(positive=dict(pos),negative=dict(neg),relaxed_recoverable=ambiguous['any_member'],authorized=dict(auth),failures=failures)

def observations(rows,cases):
    raw=Counter()
    misc=Counter()
    evidence=Counter()
    for row in rows:
        if not row['is_simple']:continue
        record=load_row(R/row["evidence"])
        try:obj=json.loads(record.get("raw",""))
        except ValueError:obj={}
        if not isinstance(obj,dict):obj={}
        place=obj.get("placement",{})
        if not isinstance(place,dict):place={}
        if row['group_id']==8:
            mode=place.get('mode',obj.get('placement_mode',obj.get('m',obj.get('status','absent'))))
            raw[mode]+=1
            misc[detail(row)]+=1
        if row['version']=='P7':
            if obj.get('status')!='ready':
                evidence["not_ready"]+=1
                continue
            required=[obj[part].get("mention") for part in ('source','target','destination') if isinstance(obj.get(part),dict)]
            if "placement" in obj:required.append(place.get("evidence"))
            if obj.get('arm_evidence') is not None:required.append(obj["arm_evidence"])
            flag=all(isinstance(t,str) and t.strip() and t in row["text"] for t in required)
            evidence["matched_input" if flag and required else "unmatched_or_missing"]+=1
    return dict(raw_visual_mode=dict(raw),point_reasons=dict(misc),p7_text_provenance=dict(evidence))

def diff(a,b,task):
    pairs=Counter()
    for x,y in zip(a,b,strict=True):
        assert x['idx']==y['idx'] and x["text"]==y["text"]
        if task in ('correct','hit') and not x['is_simple']:continue
        pairs[("both" if x[task] else "after") if y[task] else ("before" if x[task] else "neither")]+=1
    return {k:pairs[k] for k in ('both','before','after','neither')}

def evaluate():
    base=read(R/'model_comparison/summary-CDEFGHI.json')
    cases=input_rows('test')
    blind=input_rows('blind')
    comparisons=[];diagnoses={};options={}
    for p,entry in base['paths'].items():
        row_map={k:read(R/f'parameter_benchmark/{p}-{k}/scored.json') for k in entry['test']}
        best=entry["best"];options[p]=row_map[best]
        subset=diagnoses[p]={'test':{},'best':best,
                'blind':admission(read(R/f'blind_test/{p}-{best}/scored.json'),blind)}
        for v,rows in row_map.items():
            reasons=dict(Counter(detail(d) for d in rows if d["is_simple"]))
            groups={k:[d for d in rows if d['is_simple'] and d['group_id']==k] for k in (0,1,2,3,4,5,8)}
            group_summary={k:dict(n=len(g),oracle=sum(d['correct'] for d in g),gate=sum(d['inference'] for d in g),
                accepted=sum(d['accepted'] for d in g),hits=sum(d['hit'] for d in g),wrong=sum(d['risky'] for d in g)) for k,g in groups.items()}
            subset['test'][v]=dict(admission(rows,cases),reasons=reasons,groups=group_summary,
                oracle_fields=field_counts(rows,cases),system_fields=field_counts(rows,cases,True),observed=observations(rows,cases))
            assert sum(reasons.values())==296
        for a,b in (("P2","P6"),("P2","P7"),("P6","P7")):
            if a not in row_map:continue
            comparisons.append(dict(path=p,prev=a,current=b,**{k:diff(row_map[a],row_map[b],k) for k in ("correct","hit","risky")}))
    tagged=[dict(path=p,**w) for p,v in diagnoses.items() for w in v['blind']['failures']]
    save(R/'blind_test/accepted_errors.json',tagged)
    by_prompt={}
    for p,q in (('D','E'),('I','H')):
        for v in ("P2","P6","P7"):
            d=read(R/f'parameter_benchmark/{p}-{v}/scored.json');e=read(R/f'parameter_benchmark/{q}-{v}/scored.json')
            pair=by_prompt[p+q+v]=dict(gated=p,joint=q,prompt=v)
            for label,sub in ((p,d),(q,e)):
                pair[label]=dict(hit=sum(r['hit'] for r in sub),risky=sum(r['risky'] for r in sub),
                    authorized_hit=sum(r['hit'] and r['passed_auth'] for r in sub),authorized_risk=sum(r['risky'] and r['passed_auth'] for r in sub))
    save(R/'semantic_slots/paired.json',dict(versions=comparisons,gated_vs_self=by_prompt))
    save(R/'semantic_slots/diagnosis.json',diagnoses)
    return diagnoses
if __name__=='__main__':
    for k,v in evaluate().items():
        u=v['test'][v['best']]
        print(k,u['positive'],u['observed']['raw_visual_mode'],u['observed']['p7_text_provenance'])

