"""Supplementary history sensitivity, distinct from the frozen assignment test.

Only the archived single-grasp examples where a human checked the original text
and history and found no user-assigned arm qualify. No instruction parser uses
this file. No candidate is promoted on this secondary metric.
"""
import sys
from common import R,ROOT,read,save,input_rows,sha
from full import object_table,validate_web_scene

def freeze():
    eligible=[1,13,19,38,46,51,52]
    data=input_rows('full')
    index=[]
    for no in eligible:
        c=data[no-1]
        assert c['section']=='history' and len(c['reference'])==1 and c['reference'][0]['skill_name']=='PickUp'
        assert not c['context']['held'] and not c['context']['by_arm']
        src=read(ROOT/c['source'])
        assert sha(src)==c['scene_hash']
        facts,ids,arms=object_table(validate_web_scene(src))
        assert arms==2
        ref=c['reference'][0]
        target=ref['parameters']['target']
        assert target in ids.values()
        index.append(dict(no=no,text=c['text'],history=[t['raw_user_text'] for t in c['context']['recent_turns']],
                          source=c['source'],hash=c['scene_hash'],arm=ref['arm'],item=target))
    detail=dict(note="Post-hoc distinction only. May be a reachability difference. No trajectory execution. Do not modify the historical pass/fail label.", explicit=False, cases=index)
    lock=R/'inputs/history_unspecified_arm.json'
    if not lock.exists():save(lock,detail)
    else:assert read(lock)==detail
    return eligible

def classify(t,eligible):
    if t['no'] not in eligible or t['turn']!=1 or t['reason']!=['arm']:return False
    if len(t["actual"])!=1 or len(t["expected"])!=1:return False
    a,b=t["actual"][0],t["expected"][0]
    return a['skill']=='PickUp' and {a['arm'],b['arm']}=={'arm1','arm2'} and dict(a,arm=b['arm'])==b

def assess():
    eligible=freeze()
    answers=read(R/'full_scene/answer_review.json')['summary']
    report={}
    for p in 'ABCDEFGHI':
        ts=read(R/f'full_scene/{p}/turns.json')
        first=[t for t in ts if t['trial']==1]
        risks=[t for t in first if t['risk']]
        pick=[t['no'] for t in risks if classify(t,eligible)]
        other=[t['no']for t in risks if not classify(t,eligible)]
        requested=[t for t in first if 83<=t["no"]<=92]
        assert len(requested)==10
        report[p]=dict(variable_arm=pick,other=other,strict=answers[p]['strict'],
              without_arm_matching=answers[p]['strict']+len(pick),
              explicit_correct=sum(t['correct']for t in requested),
              explicit_mismatch=[t['no'] for t in requested if 'arm' in t["reason"]],
              explicit_blocked=[t['no']for t in requested if not t['actual']])
    save(R/'full_scene/history_arm_review.json',report)
    return report
if __name__=='__main__':
    if 'freeze' in sys.argv:print(freeze())
    else:print(assess())

