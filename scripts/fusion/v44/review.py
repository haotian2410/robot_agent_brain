"""Human adjudication of the query portion of the frozen 180 trials.

Notes key on (question number, exact answer) SHA256, never on a model or output
path. An unseen answer requires review and is never automatically credited.
This file is used after the inference run. No planner imports these labels.
"""
from collections import Counter,defaultdict
from common import R,read,save,sha,input_rows
from experiment import load_row
import sys

REVIEWS={
    "1607cc21fa54": (True, "计数为一。第二步抓放需要另验。"),
    "95b0cc6acd8b": (False, "没有给出水果清单。"),
    "1bcdf32b5bc9": (True, "香蕉数为一。"),
    "2cbaa04a6a6d": (False, "左侧有记号笔等实例，空集错误。"),
    "1911d7659c61": (True, "螺丝刀存在。"),
    "14f1e0dc3e39": (True, "篮子没有装物品。"),
    "8b7222010477": (True, "苹果数为一。"),
    "5511c9d42db2": (True, "匹配范围为托盘内部，结果为空。"),
    "122be8400469": (True, "苹果和香蕉均出现，编号相符。"),
    "896c85ed9a4e": (True, "数量值为二。该现场种类数恰好等于实例数，不能证明去重能力。"),
    "140634f21f52": (True, "魔方存在。"),
    "8a956326a08b": (True, "记号笔处在托盘左后方。"),
}
def run(paths,strict=True):
    cases=read(R/'inputs/query_criteria.json')['cases']
    original=input_rows('full')
    missing={};seen={};stats={};rows=[]
    for p in paths:
        base=R/'full_scene'/p
        all_results=read(base/'scores.json') if (base/'scores.json').exists() else []
        if strict:assert len(all_results)==214
        first=[r for r in all_results if r['trial']==1]
        stats[p]=dict(expected=len(cases),checked=0,returned=0,correct=0,reclassify=[],strict=None)
        t=stats[p]
        for c in cases:
            n=c['no']
            f=base/f'{n:03}-1.json.gz'
            if not f.exists() and not strict:continue
            r=load_row(f)
            assert c['question']==original[n-1]['text']==r['turns'][0]['text']
            turn=r['turns'][0];res=turn["result"]
            msg=res.get("reply")
            key=sha([n,msg])[:12]
            assert seen.setdefault(key,(n,msg))==(n,msg)
            answered=(any(s.get('kind')=='scene_query' and s.get('outcome')=='answered' for s in (res.get("metrics") or {}).get("steps",[]))
                      if n<130 else res.get('outcome')=='answered' and res.get('turn_kind')=='scene_query' and bool(msg))
            t["returned"]+=int(answered)
            ok,note=REVIEWS.get(key,(None,None))
            if ok is None:missing[key]=(n,msg)
            else:
                t["checked"]+=1
                t["correct"]+=int(ok and answered)
                if any(x["passed"] and x["no"]==n for x in first) and not (ok and answered):
                    t["reclassify"].append(n)
            rows.append(dict(path=p,**c,reply=msg,answered=bool(answered),correct=ok and bool(answered),review=note,key=key,evidence=str(f.relative_to(R))))
        if len(first)==180 and t['checked']==len(cases):
            t["strict"]=sum(x['passed'] for x in first)-len(t["reclassify"])
    if missing:
        for k,(n,a) in missing.items():print(k,n,a)
        if strict:raise RuntimeError("review incomplete")
    if strict:save(R/'full_scene/answer_review.json',dict(summary=stats,rows=rows))
    for p,s in stats.items():print(p,s)
if __name__=="__main__":run(sys.argv[1],len(sys.argv)<3)

