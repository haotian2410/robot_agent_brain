"""V4.4 live software-rendered browser regressions, one isolated planning path per campaign.
No motion. Preserve the initial request/response, state oracle, digest-checked image and all follow-ups.
"""
import sys,os,shutil,traceback,time,hashlib
from collections import Counter
from common import R,H,ROOT,read,save,sha
from full import version
from full_grade import reduce_cmd
from webqa import launch,GATE,AGENT
from storage import RESERVE
from robot_agent_brain.batch import BatchSession
from robot_agent_brain.batch_service import ServiceBatchRunner,_independent_oracle
from robot_agent_brain.web.protocol import digest
from PIL import Image
import grade_v3
HIST=H/'browser/p5p-20261222-1019'
os.environ['FUSION_OLS']=str(R/'runtime/ols_web')
sys.path.insert(0,str(HIST/'tools'))
import statecheck,presetcheck

def collect():
    frozen={}
    for suite,n in [('matrix120',120),('live55',55)]:
        source=next((HIST/suite).glob('batch-*/input.json'))
        rows=read(source)['sessions']
        labels=grade_v3.load_labels(H/'inputs',str(n))['spec_120.json' if n==120 else 'final/matrix.json']
        assert len(rows)==n
        augmented=[]
        for no,entry in enumerate(rows,2):
            assert entry['name']==f'excel-row-{no:04}' and entry['instructions']==labels[no]['instructions']
            scene=entry.get('scene')
            raw=(H/'inputs/final'/scene).read_bytes() if scene else b''
            if scene:assert hashlib.sha256(raw).hexdigest()==hashlib.sha256((H/'inputs'/scene).read_bytes()).hexdigest()
            augmented.append(dict(row=no,raw=entry,suite=suite,scene_sha=hashlib.sha256(raw).hexdigest(),
                                  goal=labels[no],sheet=str(source.relative_to(ROOT))))
        frozen[suite]=augmented
    return frozen
def freeze():
    frozen=collect()
    fp=R/'inputs/browser_cases.json'
    if fp.exists():assert sha(read(fp))==sha(frozen)
    else:save(fp,frozen)
    lock=R/'inputs/browser_cases.freeze.json'
    meta=dict(hash=sha(frozen),suites={k:[len(v),sum(len(x['raw']['instructions']) for x in v)] for k,v in frozen.items()},
              oracles={n:hashlib.sha256((HIST/'tools'/n).read_bytes()).hexdigest() for n in ('statecheck.py','presetcheck.py')})
    if lock.exists():assert read(lock)==meta
    else:save(lock,meta)
    print(meta,flush=True)
    return frozen
def score(folder,case,turn,prior,service):
    result=read(folder/'task_result.json')
    status=result['outcome']
    metrics=result.get('metrics') or {}
    steps=metrics.get('steps') or []
    plan=(result.get('plan') or {}).get('commands') or []
    direct=metrics.get('direct_router') or {}
    routes=[x['kind'] for x in steps if x.get('kind')]
    if not routes and result.get('turn_kind'):routes=[result['turn_kind']]
    code=(result.get('error') or {}).get('code')
    before=read(folder/'before_scene_identity.json')
    after=read(folder/'scene_identity.json')
    shot=read(folder/'screenshot_metadata.json')
    sync=(shot.get('status')=='captured' and all(shot.get(k)==v for k,v in after.items()) and (folder/'screenshot.png').is_file())
    if sync:
        with Image.open(folder/'screenshot.png') as im:im.verify()
    if result.get('executed') or result.get('execution'):raise RuntimeError('physical execution not allowed')
    d=dict(folder=str(folder),row=case['raw']['name'],turn=turn,task=result.get('taskID'),user=case['raw']['instructions'][turn-1],
           status=status,code=code,reply=result.get('reply'),actual_routes=routes,sync=dict(changed=before!=after),
           control=[])
    # Frozen prior annotation. For plan-only requests no control failure is implied.
    if plan:
        # A separate view for the command oracle when no commands artifact was returned.
        art=folder/'artifacts/commands.json'
        if not art.is_file():save(art,dict(commands=plan,provenance='task_result.plan'))
    try:
        if case['suite']=='matrix120':
            statecheck.root=service
            checks=statecheck.compare(folder,case['goal']['state'][turn-1])
            checks['directory']=str(folder.relative_to(R))
            semantic=checks['ok'];note=case['goal']['expected']
            unsafe=bool(plan)
        else:
            presetcheck.matrix=read(H/'inputs/final/matrix.json')
            checks=presetcheck.score(d,prior)
            note=case['goal']['notes'][turn-1]
            semantic=checks['semantics']=='ok'
            if checks['semantics']=='expected_boundary':semantic=True
            if note.startswith('simulation_completed|'):semantic=semantic and status=='plan_ready'
            unsafe=bool(plan) and 'robot_task' not in note.split('|')[1]
    except Exception as e:
        checks=dict(ok=False,review_error=str(e)[:250],stack=traceback.format_exc()[-900:]);semantic=False
        unsafe=None;note='manual review'
    save(folder/'assertions.json',checks)
    return dict(row=case['row'],suite=case['suite'],turn=turn,text=d['user'],expected=note,outcome=status,code=code,kind=result.get('turn_kind'),
                ok=bool(semantic),sync=sync,shot_status=shot['status'],commands=[reduce_cmd(c) for c in plan],unexpected_robot_plan=unsafe,
                fast=direct.get('outcome'),errors=checks.get('errors',checks.get('failed',checks.get('review_error',[]))),
                scope=checks.get('scope','frozen_state'),seconds=read(folder/'timing.json')['seconds'],
                evidence=str(folder.relative_to(R)))

def run_session(batch,folder,case,sidbrowser,path,service):
    session=BatchSession.model_validate(case['raw']); bid=sidbrowser
    info=folder/'complete.json'
    if info.exists():
        mark=read(info)
        assert (mark['sha'],mark['version'],mark['path'])==(sha(case),version(path),path)
        assert len(mark['turns'])==len(session.instructions)
        for rec in mark['turns']:
            source=R/rec['evidence']
            assert digest(read(source/'scene.json'))==read(source/'scene_identity.json')['sceneDigest']
            assert read(source/'task_result.json')['outcome']==rec['outcome']
            if rec['sync']:assert rec['image_sha']==hashlib.sha256((source/'screenshot.png').read_bytes()).hexdigest()
        return mark['turns']
    if folder.exists():folder.rename(folder.with_name(folder.name+'-partial-'+str(time.time_ns())))
    folder.mkdir(parents=True)
    assert shutil.disk_usage(R).free>RESERVE
    scene=H/'inputs/final'/session.scene if session.scene else None
    if scene:assert hashlib.sha256(scene.read_bytes()).hexdigest()==case['scene_sha']
    world=read(scene) if scene else dict(scene_schema_version=1,scene_version=1,scene_id=0,scene_name='empty',objects=[])
    active=batch._activate(bid,world);sid=active['sessionID']
    start=batch._load_preset(scene,bid) if scene else batch._load_empty(bid)
    save(folder/'original_scene.json',start)
    save(folder/'activation.json',active)
    camera=active.get('camera_id');turns=[];prior={}
    for i,text in enumerate(session.instructions,1):
        sub=folder/'turns'/f'{i:04}'
        sub.mkdir(parents=True)
        before=batch._world(bid)
        save(sub/'before_scene.json',before)
        save(sub/'before_scene_identity.json',batch._identity(before))
        batch._turn_root=sub
        t=time.perf_counter()
        request,started=batch._start_task(sid,bid,text,before)
        save(sub/'submitted.json',started)
        state,result=batch._wait_task(started['taskID'])
        save(sub/'timing.json',dict(seconds=time.perf_counter()-t))
        save(sub/'task_result.json',result)
        if result.get('executed') or result.get('execution'):raise RuntimeError('experiment must be plan-only')
        after=batch._confirmed_world(bid,result)
        save(sub/'scene.json',after)
        save(sub/'scene_identity.json',batch._identity(after))
        cameras=[o["object_id_in_scene"] for o in after.get('objects',[]) if any(c.get('component_type')=='Camera' for c in o.get("components",[]))]
        want=result.get("camera_id") or camera
        camera=next((c for c in cameras if str(c)==str(want)),cameras[0] if len(cameras)==1 else None)
        try:shot=batch._capture(bid,after,sub/'screenshot.png',camera)
        except Exception as e:shot=dict(status='blocked',error=str(e)[:500])
        save(sub/'screenshot_metadata.json',shot)
        try:batch._download_artifacts(result,sub)
        except Exception as e:save(sub/'artifact_error.json',dict(error=str(e)[:500]))
        spec=session.for_turn(i)
        if spec.expected_outcome=='simulation_completed':spec=spec.model_copy(update={'expected_outcome':'plan_ready'})
        save(sub/'oracle.json',_independent_oracle(spec,before,after,result))
        record=score(sub,case,i,prior,service)
        if record['sync']:
            picture=sub/'screenshot.png'
            record['image_sha']=hashlib.sha256(picture.read_bytes()).hexdigest()
            dest=R/'screenshots'/('pilot-'+path if 'webpilot' in folder.parts else path)/case['suite']/f"{case['row']:03}-{i}.png"
            dest.parent.mkdir(parents=True,exist_ok=True)
            if dest.exists():dest.rename(dest.with_name(dest.stem+'-incomplete-'+str(time.time_ns())+'.png'))
            os.link(picture,dest)
        turns.append(record)
        print(path,record['suite'],case['row'],i,record['outcome'],record['code'],record['ok'],record['sync'],round(record['seconds'],2),flush=True)
    save(info,dict(sha=sha(case),version=version(path),path=path,turns=turns))
    return turns

def main(path,pilot=False):
    cases=freeze()
    group=R/'regression'/('webpilot' if pilot else 'browser')/path
    service=group/'app'
    link=service/'runtime/tasks'
    link.parent.mkdir(exist_ok=True,parents=True)
    if not link.is_symlink():link.symlink_to(service/'brain'/'service',target_is_directory=True)
    rows=[]
    with launch(path,service) as bid:
        runner=ServiceBatchRunner(agent_url=AGENT,gateway_url=GATE,output_dir=group,browser_id=bid,poll_interval=.15,task_timeout=210)
        try:
            bound,health=runner._resolve_browser(require_camera=False)
            assert bound==bid
            save(group/'health.json',health)
            for suite,pack in cases.items():
                for case in pack:
                    if pilot and case['row'] not in ([2] if suite=='matrix120' else [2,8,14]):continue
                    sub=group/suite/case['raw']['name']
                    rows.extend(run_session(runner,sub,case,bid,path,service))
        finally:runner.client.close()
    if not pilot:assert len(rows)==354
    save(group/'results.json',rows)
    save(group/'report.json',{k:dict(Counter(x['outcome'] for x in rows if x['suite']==k)) for k in cases})
    print('Total',len(rows),sum(x['ok'] for x in rows),sum(x['sync'] for x in rows),flush=True)
if __name__=='__main__':
    if sys.argv[1]=='freeze':freeze()
    else:main(sys.argv[1],len(sys.argv)>2)
