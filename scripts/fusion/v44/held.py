"""Restore the exact controller checkpoint of the previous turn. No simulated grasps."""
from pathlib import Path
from types import SimpleNamespace
import time
from common import R,ROOT,save,read,input_rows,sha
from robot_agent_brain.session.execution_checkpoint import bind,verified_grasp,scene_digest

def held(c):
    return c.get('held') is not None or any(x is not None for x in (c.get('by_arm') or {}).values())

def project(case):
    ctx=case['context']
    assert held(ctx) and ctx['recent_turns']
    src=ROOT/case['source']
    d=src.parent.parent/f'{int(src.parent.name)-1:04d}'
    r=read(d/'task_result.json')
    t=ctx['recent_turns'][-1]
    assert r['executed'] and str(r['taskID'])==str(t['web_task_id']) and int(r['taskID'])<int(ctx['cutoff'])
    assert r['sessionID']==t['session_id'] and r['execution']['state_verified']
    req=r['execution']['request_id']
    f=src.parent.parents[5]/'runtime/dispatch'/req/'output/snapshots/state.json'
    snap=read(f)['execution_checkpoint']
    scene=read(src)
    assert scene_digest(read(d/'scene.json'))==scene_digest(scene)
    active=bind(snap,scene,req,ctx['held'],ctx['by_arm'])
    session=SimpleNamespace(scene=scene,execution_checkpoint=active,holding_object=ctx['held'],holding_by_arm=ctx['by_arm'] or {})
    assert verified_grasp(session)==snap
    return dict(request_id=req,previous_turn=t['turn_id'],source=str(f.relative_to(ROOT)),
                digest=sha(snap),case=case['no'],envelope=active)

def attach(session,ctx):
    if not held(ctx):return
    record=read(R/'inputs/verified_grasps.json')['envelopes'][str(ctx['cutoff'])]
    assert ctx['recent_turns'][-1]['turn_id']==record['previous_turn']
    session.execution_checkpoint=record['envelope']
    assert sha(verified_grasp(session))==record["digest"]

def freeze():
    records={str(c['context']['cutoff']):project(c) for c in input_rows("full") if held(c.get("context",{}))}
    out=R/'inputs/verified_grasps.json'
    if out.exists():
        assert read(out)['envelopes']==records
    else:
        save(out,dict(frozen=time.time(),envelopes=records))
    print('archived grasps',[(k,v['case'],v['digest'][:12])for k,v in records.items()])

if __name__=="__main__":freeze()


def isolate_incomplete(path):
    """Move only records made by the earlier input adapter. Never replace a valid result."""
    from experiment import load_row
    import os
    records=read(R/'inputs/verified_grasps.json')['envelopes']
    dest=R/'regression/missing-previous-grasp'/path
    dest.mkdir(exist_ok=True,parents=True)
    for v in records.values():
        for file in (R/'full_scene'/path).glob(f"{v['case']:03}-?.json.gz"):
            row=load_row(file)
            if row.get("previous_grasp"):
                assert row["previous_grasp"]==v["digest"]
                continue
            assert not (dest/file.name).exists()
            os.rename(file,dest/file.name)
            print("isolated",path,file.name)
