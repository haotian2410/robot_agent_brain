"""Offline reader for paired first runs. No service calls or execution controls."""
import json, sys, html
from common import *
from metrics44 import LABELS
from experiment import load_row
from full_grade import grade
from held import held

def pack(paths,partial=False):
    known=read(R/'inputs/query_criteria.json')['cases']
    cases=input_rows("full")
    review=R/'full_scene/answer_review.json'
    verdict={(r['path'],r['no']):r for r in read(review)['rows']} if review.exists() else {}
    rows={}
    for p in paths:
        fp=R/'full_scene'/p; group={}
        for f in sorted(fp.glob('???-?.json.gz')):
            trial=load_row(f)
            c=cases[trial['no']-1]
            if held(c.get('context',{})) and not trial.get('previous_grasp'):continue
            g=grade(c,trial)
            answer=verdict.get((p,c['no']))
            for k,(t,source) in enumerate(zip(g['turns'],trial['turns'],strict=True)):
                t['reply']=source['result'].get('reply')
                t['router']={q:t['router'].get(q) for q in ('outcome','reason','preflight_s','candidate') if q in t['router']}
                t['notes']=answer['review'] if not k and answer else None
                if t['notes'] and not answer["correct"]:t['correct']=False;t['reason'].append('query_answer')
                t['trace']=[str(doc.relative_to(R)) for z in source['calls'] if z.get('request_id') and (doc:=fp/'trace'/z['stage']/(z['request_id']+'.json')).is_file()]
            g.update(passed=all(t["correct"] for t in g['turns']),file=str(f.relative_to(R)))
            group.setdefault(str(g['no']),[]).append(g)
        if not partial:assert len(group)==180 and sum(len(v) for v in group.values())==214
        rows[p]=group
    modules=read(R/'model_comparison/summary-CDEFGHI.json')['paths']
    modules={p:{k:z['test'][z['best']][k] for k in ('correct','simple','accepted','wrong','authorized_wrong','hit','semantic_success')} for p,z in modules.items()}
    return dict(cases=[dict(no=x['no'],text=x['text'],follow=(x.get('follow')or{}).get('text'),section=x['section'],
                    check=next((q['criteria'] for q in known if q['no']==x['no']),None)) for x in cases],
                paths={p:LABELS[p] for p in paths},records=rows,modules=modules,partial=partial)

def run(paths,partial):
    view=pack(paths,partial)
    page=Path(__file__).with_name("inspector.html").read_text()
    body=page.replace('/* EVIDENCE */',json.dumps(view,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c').replace('>','\\u003e'))
    f=R/("tools/qa/preview.html" if partial else "review.html")
    f.write_text(body)
    print(f, f.stat().st_size)
if __name__=='__main__':run(sys.argv[1],len(sys.argv)>2)

