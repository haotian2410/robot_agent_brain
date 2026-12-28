"""Score literal JSON fields on a separate copy, before Schema and compiler rejection.

This report never recovers invalid plans and never affects the primary pass rate.
It separates absent fields, wrong values, and valid fields in rejected proposals.
"""
from collections import Counter,defaultdict
import json,math
from common import R,read,save,input_rows,sha
from experiment import load_row
from slots import UNITS
from robot_agent_brain.models.fusion_router import _unique_fields

def scalar(a):
    return isinstance(a,(float,int)) and not isinstance(a,bool) and math.isfinite(a)
def unpack_raw(record,v):
    try:o=json.loads(record['raw'],object_pairs_hook=_unique_fields)
    except (KeyError,ValueError,TypeError):return {},'no_json'
    if not isinstance(o,dict) or o.get("status")!="ready":return {},'not_ready'
    task=o.get('task')
    kind="target" if task in ("Open","Close") else "source"
    if v=="P2":return dict(task=task,s=o.get(kind+"_id"),d=o.get('destination_id'),
        r=o.get("relation"),m=o.get("placement_mode"),layer=o.get("layer"),distance_m=o.get("distance_m"),arm=o.get("arm")),"ready"
    val=o["placement"] if isinstance(o.get('placement'),dict) else o
    dis=val.get("distance")
    if isinstance(dis,dict) and scalar(dis.get("value")) and dis.get("unit")in UNITS:
        dis=dis['value']*UNITS[dis['unit']]
    def ref(key):
        return o[key].get('id')if isinstance(o.get(key),dict)else o.get(key)
    a=o.get("arm")
    return dict(task=task,s=ref(kind),d=ref("destination"),r=val.get("relation"),m=val.get("mode"),layer=val.get("layer"),
                distance_m=dis,arm={"left":"arm1","right":"arm2"}.get(a,a)),"ready"

def compare(v,want):
    if v is None:return "missing"
    if scalar(want):
        return 'ok' if scalar(v) and math.isclose(want,v,abs_tol=1e-7) else 'wrong'
    return 'ok' if v==want else 'wrong'

def audit(p,v):
    corpus=input_rows("test")
    scored=read(R/f'parameter_benchmark/{p}-{v}/scored.json')
    fields=defaultdict(Counter); details=[]
    reason=Counter();status=Counter();extra=Counter()
    for d,c in zip(scored,corpus,strict=True):
        if not c.get('expected'):continue
        record=load_row(R/d['evidence'])
        assert sha(c)==record['case_sha']
        raw,kind=unpack_raw(record,v);mark=d['raw_status']
        status[mark]+=1
        g=dict(task=c['task'],**c['expected'])
        wrong={key:compare(raw.get(key),value) for key,value in g.items()}
        unexpected=[key for key in ('distance_m','layer') if key not in g and raw.get(key) is not None]
        extra.update(unexpected)
        count=dict(wrong)
        if "layer" in g:count["layer_mechanism" if c['group']==5 else "layer_surface"]=wrong["layer"]
        if c['group']==2:count['direction']=wrong['r']
        if 'm' in g:count['mode_'+g['m']]=wrong['m']
        if g.get("d") is not None:
            count["role_pair"]="wrong" if 'wrong' in (wrong["s"],wrong["d"]) else (
                "missing" if 'missing' in (wrong["s"],wrong["d"]) else 'ok')
            if raw.get("s")==g["d"] and raw.get("d")==g["s"]:extra['source_destination_swapped']+=1
        for k,a in count.items():
            fields[k][a]+=1
            if a=="ok" and not d["proposed"]:fields[k]['ok_but_whole_rejected']+=1
        clause='none'
        if not d['correct']:
            if kind!="ready":clause=kind
            elif set(wrong.values())=={"ok"}:
                clause=mark+"_despite_required_fields"
            elif 'wrong' in wrong.values():clause='wrong_field'
            else:clause='missing_field'
        reason[clause]+=1
        for k,outcome in wrong.items():
            if d['proposed']:
                assert (outcome=='ok')==(k not in d['oracle_wrong']),(d['evidence'],k,outcome,d)
        details.append(dict(index=d['idx'],raw=raw,required=g,field_grades=wrong,disposition=mark,
                            diagnostic=clause,extra=unexpected,source=d['evidence']))
    assert len(details)==296
    counts={k:{**{f:v[f]for f in ("ok","missing","wrong","ok_but_whole_rejected")},'n':sum(v[f]for f in ("ok","missing","wrong"))}for k,v in fields.items()}
    save(R/f"semantic_slots/raw/{p}-{v}.json",details)
    return dict(components=counts,extras=extra,diagnoses=reason,status=status)
if __name__=='__main__':
    out={}
    for p in "DEFGHI":
        out[p]={}
        for v in ('P2','P6','P7'):
            z=out[p][v]=audit(p,v)
            print(p,v,*(z['components'][k]['ok'] for k in ['role_pair','direction','distance_m','arm','layer_mechanism','layer_surface','mode_visual','mode_relation']),sum(n for key,n in z['diagnoses'].items() if key.endswith('despite_required_fields')))
    save(R/'semantic_slots/raw_fields.json',out)

