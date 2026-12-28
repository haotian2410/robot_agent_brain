"""Isolated V4.4 planning paths. AgentService, original validator/compiler, no controller."""
import copy, json, os, shutil, sys, time, traceback, uuid
from pathlib import Path
import httpx
from common import R, ROOT, V, read, save, sha, BIG, SMALL, EMB, MODELS, GATED, input_rows
from experiment import write_row,load_row
from storage import RESERVE
from robot_agent_brain.config import BrainConfig
from robot_agent_brain.web.service import AgentService
from robot_agent_brain.web.protocol import StartTask, SessionRequest, digest, validate_web_scene
from robot_agent_brain.session.conversation_memory import ConversationMemory
from robot_agent_brain.v4.light_truth import object_table
from test_web_gateway import Browser, adapter

OLS='http://127.0.0.1:18000'

def version(path):
    return 'original' if path in "ABC" else read(R/f'model_comparison/{path}.json')['best']

def config(out,path,vis=False,v=None):
    ver=v or version(path)
    mode=MODELS[path]
    options=dict(light_url=BIG if mode=="27b" else SMALL, light_model="v44-"+mode, light_prompt=ver if ver in ("P0","P1","P2") else "P2",
        light_route='jev' if path in GATED else 'joint',base_url=BIG,model="v44-27b",fusion_router_url=EMB,
        fusion_router_model='Qwen3-0.6B',fusion_router_weights=R/'backup/06.npz',direct_router_weights=R/'backup/router.npz',
        light_weights=R/'backup/truth.npz',light_visual_weights=R/'backup/vision.npz',light_margin=.2,direct_router_domain_margin=.3,
        context_mode='v3.1',robot_planner='v4',truth_variant='B',fusion_evidence_dir=out/'trace',execution_enabled=False,vision=vis,
        asset_geometry_cache=str(V/'runtime/catalog/geometry.json'),output_dir=str(out/'service'),debug=True)
    cfg=BrainConfig.load('config/webeditor_ols_latest.json',overrides=options)
    assert cfg.execution_enabled is False and cfg.base_url.rstrip('/')==BIG
    return cfg

def direct_authorized(text):
    from robot_agent_brain.models.fusion_router import protect_actions, RouteError
    from robot_agent_brain.contracts.decomposition import SubtaskKind
    from robot_agent_brain.semantics.action_language import robot_arrangement
    from robot_agent_brain.semantics.task_domain_policy import explicit_dual_arm
    try:
        protect_actions([text],[SubtaskKind.ROBOT_TASK])
    except RouteError:
        return False
    return not (robot_arrangement(text) or explicit_dual_arm(text))

def configure(p,path,ver):
    if path in "ABC":
        p.light=None
        if path=="A":p.fusion_router.direct=None
        if path=="C":
            # The deployed direct gate still checks scene, lifecycle, held state and preflight.
            # Only the binary model decision is replaced in this experimental provider.
            # B normally evaluates all three deterministic policies inside
            # its JEV probe. C omits the two classifier heads, not those policies.
            p.probe_direct=direct_authorized
        return
    light=p.light
    if not light:raise RuntimeError('light planner missing')
    if ver in ('P0','P1','P2'):return
    from slots import prompt,extract
    def fill(text,task,objects,arms):
        payload=prompt(text,task,objects,arms,light.cfg.light_model,ver)
        schema=payload['response_format']['json_schema']['schema']
        return light._run('task_parameters',light.cfg.light_url.rstrip('/')+'/chat/completions',payload,
                          lambda values,log:extract(text,task,objects,arms,ver,schema,values)[1])
    light.fill=fill

class SceneReplay(Browser):
    """Use archived pre-turn scene documents. Never send fake RGB as perceptual evidence."""
    def world(self):return self.scene.raw_document()
    def handle(self,request):
        path=request.url.path
        if path=='/commitWorld':
            self.calls.append((request.method,path))
            body=json.loads(request.content)
            scene=validate_web_scene(body['scene'])
            self.scene=scene
            self.receipt=dict(transactionID=body["transactionID"],browserID="b",status="committed",
                scene_id=scene.scene_id,scene_version=scene.scene_version,sceneDigest=digest(body["scene"]),rejected_objects=[])
            return httpx.Response(200,json=self.receipt)
        if path=='/getWorld' and not self.scene.objects:
            self.calls.append((request.method,path))
            doc=self.world()
            return httpx.Response(200,json=doc,headers={"X-World-Source":"live","X-Browser-ID":"b",
                "X-Playback-State":"stopped","X-Scene-Digest":digest(doc),"X-Next-Object-ID":str(self.next_id)})
        if path in ('/get2DAABB' ,'/captureScene'):
            self.calls.append((request.method,path))
            return httpx.Response(409,json=dict(error='replay_has_no_live_frame'))
        if path in ('/loadTrajs','/playTrajectory','/execute','/updateTraj'):
            raise AssertionError('forbidden controller request')
        return super().handle(request)

def setup(out,path,vis=False,ver=None,browser=None,**opts):
    out.mkdir(exist_ok=True,parents=True)
    ver=ver or version(path)
    cfg=config(out,path,vis,ver)
    b=browser or SceneReplay()
    platform=opts.pop('platform_factory',lambda binding:adapter(b,out / binding['id'] / 'gateway_transactions'))
    svc=AgentService(cfg,joint_inventory=V/'runtime/catalog/joints.json',ols_url=OLS,gateway_url='http://127.0.0.1:18098',
                     platform_factory=platform,**opts)
    configure(svc.app.provider,path,ver)
    return svc,b

def restore(svc,sid,scene,context):
    if not context:return
    session=svc.app.get_session(sid)
    # Restore available evidence exactly at the pre-turn checkpoint. A newly
    # issued session ID takes ownership of historical object pointers.
    if session.scene is None:
        svc.app.accept_browser_scene(sid,scene,platform_object_ids=svc._initial_platform(scene)[1])
    turns=copy.deepcopy(context['recent_turns'])
    def rekey(v):
        if isinstance(v,dict):
            for key in v:
                if key in ('owner','session_id'):v[key]=sid
                else: rekey(v[key])
        if isinstance(v,list):
            for row in v:rekey(row)
    rekey(turns)
    proven=read(R/'inputs/previous_execution.json')
    for t in turns:t['executed']=proven[t['turn_id']]
    assert all(int(t['web_task_id'])<int(context['cutoff']) for t in turns)
    pend=copy.deepcopy([context['pending']] if context.get('pending') else [])
    rekey(pend)
    session.conversation_memory=ConversationMemory(recent_turns=turns,pending_context=pend)
    if pend:
        from checkpoint import recover
        recover(session,sid,read(R/'inputs/checkpoints.final.json')[str(context['cutoff'])])
    session.session_turn_index=len(turns)
    session.holding_object=context.get('held')
    session.holding_by_arm=context.get('by_arm') or {}
    from held import attach
    attach(session,context)
    svc.app._save_session(sid)

def object_facts(scene):
    if not scene.objects:return []
    rows,ids,arms=object_table(scene)
    return [{**t,"id":ids[t['id']]} for t in rows]

def invoke(svc,b,sid,text,fresh=False,request_id=None):
    before=digest(b.scene)
    task=StartTask(command=text,scene=b.scene.raw_document(),sceneDigest=before,sessionID=sid,browserID='b',
        clientRequestID=request_id or uuid.uuid4().hex,language="en-US" if text.isascii() else "zh-CN",new_task=fresh)
    rec,created=svc.tasks.submit(task)
    if not created:raise RuntimeError("unexpected initial replay")
    t=time.perf_counter()
    svc.execute(rec['id'])
    elapsed=time.perf_counter()-t
    result=svc.tasks.get(rec['id'])['result']
    duplicate,created=svc.tasks.submit(task)
    assert not created and duplicate['id']==rec['id']
    if b.trajectories:raise RuntimeError("unexpected execution artifact")
    if result.get('executed') and (result.get('plan') or {}).get('commands'):
        raise RuntimeError("unexpected robot execution flag")
    return dict(sid=sid,tid=rec['id'],text=text,seconds=elapsed,before=before,after=digest(b.scene),objects=object_facts(b.scene),
        result=result,duplicate_reused=True,calls=(result.get('metrics') or {}).get('model_call_details') or [])

class Runner:
    def __init__(self,out,path,v=None):
        self.out=out
        self.path=path
        self.version=v or version(path)
        self.svc,self.b=setup(out,path,ver=self.version)

    def restart(self,sid):
        if hasattr(self.svc.tasks,"close"):self.svc.tasks.close()
        self.svc,self.b=setup(self.out,self.path,ver=self.version,browser=self.b)
        self.svc.activate(SessionRequest(browserID='b',sessionID=sid))

    def one(self,case,rep=1):
        source=ROOT/case['source']
        doc=read(source)
        assert sha(doc)==case['scene_hash']
        b=self.b
        b.scene=validate_web_scene(doc)
        b.next_id=1+max((o.object_id_in_scene for o in b.scene.objects),default=0)
        b.calls=[];b.receipt=None
        sid=self.svc.activate(SessionRequest(browserID='b',scene=doc))['sessionID']
        restore(self.svc,sid,b.scene,case.get('context'))
        result=dict(no=case['no'],trial=rep,case_hash=sha(case),path=self.path,version=self.version,start=time.time(),
                    initial=object_facts(b.scene),turns=[])
        from held import held
        if held(case.get('context',{})):
            result['previous_grasp']=sha(self.svc.app.get_session(sid).execution_checkpoint['snapshot'])
        result['turns'].append(invoke(self.svc,b,sid,case['text']))
        if case.get('follow'):
            follow=case['follow']
            if follow['restart']:self.restart(sid)
            result['turns'].append(invoke(self.svc,b,sid,follow['text'],follow['new_task']))
        result['gateway_calls']=b.calls
        result['finish']=time.time()
        return result

def valid(f,c,path,rep,v):
    if not f.exists():return False
    x=load_row(f)
    assert (x['no'],x['trial'],x['case_hash'],x['path'],x['version'])==(c['no'],rep,sha(c),path,v)
    assert len(x["turns"])==1+bool(c.get('follow')) and all(t['duplicate_reused'] and t['result'].get('outcome') for t in x['turns'])
    return True

def run(path,cases,dir='full_scene',v=None,all_reps=True):
    ver=v or version(path)
    out=R/dir/path
    r=Runner(out,path,ver)
    for rep in (1,2,3) if all_reps else (1,):
        for case in cases:
            if case['replicates']<rep:continue
            name=f"{case['no']:03}-{rep}"
            f=out/(name+'.json.gz')
            if valid(f,case,path,rep,ver):continue
            if shutil.disk_usage(R).free<RESERVE:raise RuntimeError('disk reserve')
            try:row=r.one(case,rep)
            except Exception:
                save(out/'diagnostics'/(name+'-'+str(time.time_ns())+'.json'),dict(case=case['no'],error=traceback.format_exc()))
                raise
            write_row(f,row)
            valid(f,case,path,rep,ver)
            for turn in row['turns']:
                res=turn['result'];direct=(res.get('metrics') or {}).get("direct_router") or {}
                print(path,name,turn['text'],res['outcome'],(res.get("error") or {}).get("code"),
                      direct.get("outcome"),[x['stage'] for x in turn['calls']],round(turn['seconds'],2),flush=True)
    return out

if __name__=='__main__':
    cases=input_rows('full')
    assert sha(cases)==read(R/'inputs/full.freeze.json')['hash']
    if len(sys.argv)>2:
        cases=[cases[int(i)-1] for i in sys.argv[2:]]
    for path in sys.argv[1]:
        run(path,cases,os.getenv('DEST','full_scene'),os.getenv('TRIAL_PROMPT'),all_reps=len(sys.argv)==2)
