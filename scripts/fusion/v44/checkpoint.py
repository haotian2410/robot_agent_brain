"""Replay only facts available before the current request. Check every V3.1 memory projection."""
from common import R,ROOT,sha,read,save,input_rows
import copy,json
from robot_agent_brain.context_v3.manifest.view import build
from robot_agent_brain.context_v3.manifest.state import read_ledger
from robot_agent_brain.context_v3.projection import present
from robot_agent_brain.contracts.turn import BrainTurn
from robot_agent_brain.context_v3.contracts import RoleSet
from robot_agent_brain.web.protocol import digest,validate_web_scene,SessionRequest

def previous(case):
    here=(ROOT/case['source']).parent
    req=read(here/'task_result.json')['metrics']['model_call_details'][0]
    assert req['stage']=='context_decomposition'
    # Only the pre-request projection is accessible here. Ignore the inference response.
    old=read(here.parents[5]/'diagnostics/context_decomposition'/(req['request_id']+'.json'))['request']['messages'][-1]['content']
    return json.loads(old)['memory']

def pending_payload(case):
    here=(ROOT/case['source']).parent
    prev=here.parent/f"{int(here.name)-1:04}"
    req=read(prev/'task_result.json')
    assert req['outcome']=='clarification_required' and int(req['taskID'])<int(case['context']['cutoff'])
    mem=previous(case)
    assert mem['goal_state']=='waiting_user' and len(mem['pending'])==1
    ref=mem['pending'][0]
    role=ref['select']; candidates=mem['references'][ref['roles'][role]]
    assert candidates['scope']=='candidates'
    original=read(prev/'canonical_payload.json')
    assert original['instruction']==ref['instruction']==case['context']['pending']['instruction']
    assert digest(read(prev/'scene.json'))==digest(read(here/'before_scene.json'))
    return dict(canonical=original,arguments=ref["arguments"],role=role,candidates=candidates,source=str(prev.relative_to(ROOT)))

def recover(session,sid,pre):
    scene=session.scene
    memory=session.conversation_memory
    item=memory.pending_context[0]
    canonical=BrainTurn.model_validate(pre["canonical"])
    # Recover the whole candidate pool only when every kind is uniquely count-matched.
    ids=[]
    for kind,n in pre['candidates']['members'].items():
        hits=[o.object_id_in_scene for o in scene.objects if present(session,sid,[o.object_id_in_scene]).kinds==(kind,)]
        assert len(hits)==n
        ids.extend(hits)
    assert len(ids)==pre['candidates']['count']
    item.unresolved=pre['role']
    item.roles={pre['role']:present(session,sid,ids)}
    item.scene_digest=digest(scene)
    item.canonical=canonical.model_dump(mode='json')
    item.catalog_revision=canonical.asset_catalog_revision
    state,items=read_ledger(memory,sid)
    assert not state.blocked
    for key,arg in pre['arguments'].items():
        n=arg.get('count')
        if not isinstance(n,int):continue
        items[0].origin.groups[key]=RoleSet(mode='one' if n==1 else 'exact',
            requested_count=n,candidate_ids=ids if key==pre['role'] else [])
    state.state='waiting_user'
    memory.manifest=state
    memory.pending_context=items

def verify():
    from full import restore,Runner
    cases=input_rows('full')[:52]
    checks={}
    extra={str(c['context']['cutoff']):pending_payload(c) for c in cases if c['context'].get('pending')}
    path=R/'inputs/checkpoints.final.json'
    if path.exists():assert read(path)==extra
    else:save(path,extra)
    executed={}
    for c in cases:
        origin=(ROOT/c['source']).parent
        previous_session=read(origin/'task_result.json')['sessionID']
        records=read(origin.parents[5]/'runtime/tasks'/previous_session/'session_state.json')['conversation_memory']['recent_turns']
        for row in records:
            if int(row['web_task_id'])<int(c['context']['cutoff']):
                key=row['turn_id']
                assert key not in executed or executed[key]==row['executed']
                executed[key]=row['executed']
    d=R/'inputs/previous_execution.json'
    if d.exists():assert read(d)==executed
    else:save(d,executed)
    runner=Runner(R/'runtime/preflight-restore','B')
    for c in cases:
        src=read(ROOT/c['source'])
        scene=validate_web_scene(src)
        runner.b.scene=scene
        sid=runner.svc.activate(SessionRequest(browserID='b',scene=src))['sessionID']
        restore(runner.svc,sid,scene,c['context'])
        now=build(runner.svc.app.get_session(sid),sid,c['text'],'replay',planning_only=True).memory
        before=previous(c)
        checks[str(c['no'])]=dict(old=before,current=now,same=before==now,
            different=[k for k in set(before)|set(now) if before.get(k)!=now.get(k)])
    save(R/'memory/recovered.json',checks)
    print(len(checks),'matched',sum(q['same'] for q in checks.values()))
    from collections import Counter
    print(Counter(k for q in checks.values() for k in q['different']))
if __name__=='__main__':verify()
