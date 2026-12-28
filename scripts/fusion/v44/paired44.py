"""Paired post-hoc estimates within the fixed sample and conservative task-safety diagnostics.

The 40 simple commands, other requests and registered strata have different
sampling weights. Bootstrap complete groups within each stratum, never turns.
Model order is fixed, so these diagnostics do not quantify load drift.
"""
import sys
from collections import Counter,defaultdict
from statistics import mean
import numpy as np
from common import R, read, save, sha, input_rows
from metrics44 import dist,ratio
from full_grade import expected

def timing():
    bench=R/'gpu_performance'
    result={}
    for file in sorted((bench/'overhead').glob('?-???.json')):
        z=read(file)
        test=input_rows('full')[z['n']-1]
        assert sha(test)==z['case']
        ts=z["timing"]
        assert len(ts)==3 and len({sha(t['requests'])for t in ts})==1
        t0=dist(t['time']for t in ts)
        reads=[v for t in ts for v in t["reads"]]
        if reads:
            assert len({v['digest']for v in reads})==1
        result[file.stem]=dict(text=test['text'],live=z['original'],live_model=z['original_model'],
            gap=z['original']-z['original_model'],replay=t0,full_reads=len(reads),files=reads[0]['files'] if reads else 0,
            bytes=reads[0]['size']if reads else 0,verification=dist(sum(k['seconds']for k in t['reads'])for t in ts),
            other=dist(t['time']-sum(k['seconds']for k in t['reads'])for t in ts),proof=str(file.relative_to(R)))
    save(bench/'overhead.json',result)
    return result

def family_assessment(path, review):
    fx=R/'full_scene'/path
    heap=read(fx/'scores.json')
    assert len(heap)==214
    rows=[d for d in heap if d["trial"]==1]
    decisions=set(review["reclassify"])
    for z in rows:
        z['reviewed']=z['passed'] and z['no'] not in decisions
    by_no={v['no']:v for v in rows}
    assert len(by_no)==180 and sum(j['reviewed'] for j in rows)==review['strict']
    trials=defaultdict(list)
    for z in heap:trials[z['no']].append(z)
    repeated=read(fx/'report.json')['repeated']
    assert len(repeated)==17
    repetition=dict(n=len(repeated),stable=sum(r['stable'] for r in repeated),
        consistent_correct=sum(r['stable'] and r["passed"]==3 for r in repeated),
        always_correct=sum(r['passed']==3 for r in repeated),
        always_failed=[r['no'] for r in repeated if not r['passed']],
        unstable=[r['no']for r in repeated if not r['stable']],
        risk_trials=[(r['no'],r['trial']) for r in heap if r['risk']],
        risk_unique=sorted(set(z['no']for z in heap if z['risk'])))
    simple=[q for q in rows if q['section']=='simple']
    assert len(simple)==40
    speeds={}
    for section,z in [('simple',simple),('all', rows)]:
        ts=[t for c in z for t in c['turns']]
        def sub(data):
            return dict(n=len(data),live=dist(t['seconds'] for t in data),models=dist(t['model_seconds'] for t in data),
                gap=dist(t['seconds']-t['model_seconds'] for t in data),
                jev=dist(t['router_seconds'] for t in data),
                direct=dist(t['fast_seconds'] for t in data if t['fast_seconds']),
                calls=Counter(s for t in data for s in t['stages']))
        speeds[section]=dict(all=sub(ts),direct=sub([t for t in ts if t['accepted']]),
            regular=sub([t for t in ts if not t['accepted'] and not t["fallback"]]),
            fallback=sub([t for t in ts if t['fallback']]))
    diffs=[]
    for r in heap:
        for idx,t in enumerate(r['turns'],1):
            if t['risk']:
                diffs.append(dict(no=r['no'],trial=r['trial'],turn=idx,kind=t['reason'],user=t['text'],fast=t['accepted'],
                       goal=t['expected'],received=t['actual'],evidence=r['evidence']))
    details=dict(repetition=repetition,risks=diffs,latency=speeds,
        command_totals=sum(bool(t['actual'])for r in rows for t in r['turns']),
        authorized_discrepancies=sum(t['risk']for r in rows for t in r['turns']),
        interference=[r['no'] for r in rows if r['section']=='interference' and any(t['actual']for t in r['turns'])],
        complex=[r['no'] for r in rows if r['section']=='complex' and r['risk']],
        simple=dict(n=40,fast=sum(j['fast'] for j in simple),valid=sum(j['fast'] and j['reviewed']for j in simple),
             fast_error=[j['no']for j in simple if j['fast']and not j['reviewed']],all_valid=sum(j['reviewed']for j in simple)))
    return by_no,details
def paired(paths):
    review=read(R/'full_scene/answer_review.json')['summary']
    score={};parts={};measures={}
    for p in paths:
        score[p],parts[p]=family_assessment(p,review[p])
    groups=defaultdict(list)
    for k,t in score['B'].items():groups[t['section']].append(k)
    assert {k:len(v) for k,v in groups.items()}==dict(history=60,simple=40,complex=20,interference=20,memory=40)
    rng=np.random.default_rng(20261226)
    def quant(v):return [float(x)for x in np.quantile(v,[.025,.5,.975])]
    for k,values in [('all',list(groups.values())),('simple',[groups['simple']])]:
        draws=np.concatenate([rng.choice(v,(5000,len(v)),replace=True) for v in values],axis=1)
        keys=np.array([i for v in values for i in v])
        def array(p,field):return np.asarray([0.]+[float(score[p][i][field]) for i in range(1,181)])
        sec=array('B','seconds')
        ref=array('B','reviewed')
        result={}
        for p in paths:
            sx=array(p,'seconds');ok=array(p,'reviewed')
            good=keys[(ref[keys]>0)&(ok[keys]>0)]
            paired_d=sx-sec
            result[p]=dict(n=len(keys),checked=int(ok[keys].sum()),wins=keys[(ref[keys]<ok[keys])].tolist(),
                losses=keys[(ref[keys]>ok[keys])].tolist(),same_success=len(good),
                mean_reduction=float(1-sx[keys].sum()/sec[keys].sum()),
                success_reduction=float(1-sx[good].sum()/sec[good].sum()) if len(good) else None,
                paired_wall_difference=dist(float(x)for x in paired_d[keys]),
                ci=dict(seconds=quant(paired_d[draws].mean(axis=1)),accuracy=quant((ok-ref)[draws].mean(axis=1)),
                        reduction=quant(1-sx[draws].sum(axis=1)/sec[draws].sum(axis=1))))
        measures[k]=result
    data=dict(method="Matched first run, including reviewed query quality. Resample whole conversations within sections with replacement. 5,000 fixed draws, 2.5/50/97.5% quantiles. A sensitivity analysis conditional on cases. Model order, duplicates and shared scenes limit external validity.",
              by_path=parts,paired_vs_B=measures)
    save(R/'full_scene/paired.json',data)
    return data
if __name__=="__main__":
    timing()
    if 'full' in sys.argv:
        p=paired('ABCDEFGHI')
        for k,t in p['by_path'].items():
            print(k,t['simple']['valid'],t['repetition']['always_correct'],t['repetition']['risk_unique'],t['interference'],t['complex'])

