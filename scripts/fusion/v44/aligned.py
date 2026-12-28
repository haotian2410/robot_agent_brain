"""30 same-language commands, three data sources. Truth IDs never enter the vision branches."""
import sys,os,time,hashlib,shutil,uuid
from pathlib import Path
from common import R, V, ROOT, sha,read,save,input_rows
from matrix import data_path
from full import Runner, setup, version
from experiment import write_row,load_row
from storage import RESERVE
from robot_agent_brain.v4.vision import SimulationVisionProvider,RealVisionProvider,preview
from full_grade import reduce_cmd
# Preannotated allowed center ranges on original frames [0,1000]. Record only
# evaluation regions here, never in observation, prompt, schema or identity table.
A=[675,408,802,589]; B=[527,423,714,595]; T=[637,372,800,550]; M=[284,365,440,552]
R_BOTTLE=[415,345,592,718]; R_CUP=[207,405,440,758]
groups=[
 ('PickUp',5,7,None,14,A,None,7,[574,243,790,523],None,['请拿起苹果','把那个苹果抓起来','Pick up the apple.']),
 ('PickUp',5,8,None,14,B,None,12,[640,519,916,950],None,['帮我拿起香蕉','抓起香蕉','Grab the banana.']),
 ('PickUp',6,10,None,17,T,None,3,R_BOTTLE,None,['把水瓶拿起来','拿起瓶子','Lift the bottle.']),
 ('PickUp',6,15,None,17,M,None,3,R_CUP,None,['帮我拿起水杯','抓住杯子','Pick up the cup.']),
 ('PickUp',3,9,None,7,[400,530,573,678],None,2,[475,610,710,977],None,['拿起桌上的笔','把笔拿起来','Pick up the pen.']),
 ('PickAndPlace',6,10,15,17,T,M,3,R_BOTTLE,R_CUP,['把瓶子放在杯子左边','将水瓶放到水杯左侧','Put the bottle to the left of the cup.']),
 ('PickAndPlace',6,15,10,17,M,T,3,R_CUP,R_BOTTLE,['把杯子放到瓶子后面','请把水杯放在水瓶后方','Place the cup behind the bottle.']),
 ('Open',7,9,None,24,[64,166,438,591],None,21,[364,90,987,831],None,['打开抽屉','帮我把抽屉拉开','Open the drawer.']),
 ('Close','26',9,None,23,[60,165,484,669],None,20,[221,119,928,852],None,['关上抽屉','把抽屉推回去','Close the drawer.']),
 ('Open',7,8,None,24,[487,20,994,617],None,25,[35,0,958,553],None,['把微波炉的门打开','开一下微波炉门','Open the microwave door.'])]
def fingerprint(f):
    return hashlib.sha256(Path(f).read_bytes()).hexdigest()
def generate():
    rows=[]
    for group,(skill,sc,item,dest,sv,box,ref,rr,real,dst,seq) in enumerate(groups):
        for text in seq:
            p=data_path(sc)
            inputs=dict(sim_truth=dict(source=str(p.relative_to(ROOT)),hash=sha(read(p)),item=item,target=dest))
            for mode,kind,num,src,tgt in [('sim_vision','sim_vision',sv,box,ref),('real','real/audit',rr,real,dst)]:
                folder=V/kind/f'{num:02}'
                image=folder/'original.rgb'
                inputs[mode]=dict(source=str(image.relative_to(ROOT)),hash=fingerprint(image),camera=read(folder/'objects.json')['camera_id'],item=src,target=tgt)
            rows.append(dict(no=len(rows)+1,group=group+1,text=text,skill=skill,relation={5:'left',6:'behind'}.get(group),inputs=inputs))
    return rows
def freeze():
    artifact=R/'inputs/aligned.json'
    rows=generate()
    if artifact.exists():assert read(artifact)==rows
    else:save(artifact,rows)
    save(R/'inputs/aligned.freeze.json',dict(digest=sha(rows),n=len(rows)))
def boxhit(obs,k,ref):
    o=next((x for x in obs if x['id']==k),None)
    if not o or not ref:return False
    l,t,r,b=o['bbox_2d'];x,y=(l+r)/2,(t+b)/2
    return ref[0]<=x<=ref[2] and ref[1]<=y<=ref[3] and 0<(r-l)*(b-t)<(ref[2]-ref[0])*(ref[3]-ref[1])*2
def run(path,mode):
    selected=read(R/'model_comparison/modes_selection.json')['paths']
    if path not in selected:
        raise SystemExit(f'Excluded duplicate architecture: requested {path}, selected {selected}')
    cases=input_rows('aligned')
    assert sha(cases)==read(R/'inputs/aligned.freeze.json')['digest']
    out=R/'regression'/'modes'/path/mode
    out.mkdir(parents=True,exist_ok=True)
    if mode=='sim_truth':
        runner=Runner(out/'replay',path)
    else:
        svc,_=setup(out/'preview',path,vis=True)
        model=svc.app.provider
    rows=[]
    for c in cases:
        record=out/f"{c['no']:02}.json"
        if record.exists():
            prior=read(record)
            assert prior['case_sha']==sha(c) and prior['path']==path and prior['version']==version(path)
            rows.append(prior)
            continue
        if shutil.disk_usage(R).free<RESERVE:raise RuntimeError("reserve")
        src=c['inputs'][mode]; p=ROOT/src['source']
        assert (sha(read(p)) if mode=='sim_truth' else fingerprint(p))==src['hash']
        status=dict(no=c['no'],text=c['text'],mode=mode,path=path,case_sha=sha(c),version=version(path),expected_skill=c['skill'],correct=False,fast=False)
        error=[]
        if mode=='sim_truth':
            case=dict(no=c['no'],source=src['source'],text=c['text'],scene_hash=src['hash'])
            rec=runner.one(case)
            dest=out/f"{c['no']:02}.json.gz"
            write_row(dest,rec)
            turn=rec['turns'][0]; result=turn["result"]
            commands=(result.get("plan") or {}).get("commands",[])
            ops=[reduce_cmd(cmd) for cmd in commands]
            calls=turn['calls'];fast=((result.get("metrics") or {}).get("direct_router") or {}).get("outcome")=='direct'
            status.update(seconds=turn['seconds'],fast=fast,stages=[a['stage'] for a in calls],outcome=result['outcome'],ops=ops,
                          code=(result.get("error") or {}).get("code"),evidence=str(dest.relative_to(R)))
            if len(ops)!=1 or result['outcome']!='plan_ready':error.append('no_single_plan')
            else:
                op=ops[0]
                for fld,val in [('skill',c['skill']),('item',src['item']),('target',src['target']),('relation',c['relation'])]:
                    if op.get(fld)!=val:error.append(fld)
            assert not result['executed']
        else:
            cls=RealVisionProvider if mode=='real' else SimulationVisionProvider
            view=cls(p.read_bytes(),src['camera'])
            dest=out/f"{c['no']:02}"
            if dest.exists():dest.rename(out/(dest.name+'-incomplete-'+uuid.uuid4().hex))
            hands=dict(hands={'arm1':None},observation_id=view.meta['observation_id'])
            start=time.perf_counter()
            try:
                result=preview(model,dest,view,c['text'],mode=mode,arms=1,confirmed_hands=hands)
            except Exception as exc:
                result=dict(status='failed',task_skills=[])
                status['code']=str(exc)[:250]
            status['seconds']=time.perf_counter()-start
            if (dest/'objects.json').is_file():obs=read(dest/'objects.json')['objects']
            else:obs=[]
            calls=read(dest/'calls.json')
            assert not result.get('executed') and not result.get('dispatchable') and not (dest/'commands.json').exists()
            assert not any(a['stage'] in ('context_decomposition','task_decomposition','fusion_router','route_classification') for a in calls)
            if (dest/'manifest.json').exists():
                assert result['observation_id']==view.meta['observation_id'] and result['image_sha256']==src['hash']
            ops=result['task_skills']
            status.update(outcome=result['status'],ops=ops,fast=result.get('light_task',False),stages=[a['stage'] for a in calls],
                evidence=str(dest.relative_to(R)),object_kinds=[(o['id'],o['kind']) for o in obs])
            for role in ('item','target'):
                if not src[role]: continue
                if not any(boxhit(obs,o['id'],src[role]) for o in obs):error.append('detection_'+role)
            if len(ops)!=1 or result['status']!='ready':error.append('no_single_plan')
            else:
                op=ops[0]
                if op['skill']!=c['skill']:error.append('skill')
                if op.get('relation')!=c['relation']:error.append('relation')
                if not boxhit(obs,op.get('item'),src['item']):error.append('item')
                if src['target'] and not boxhit(obs,op.get('target'),src['target']):error.append('target')
                if not read(dest/'commands.preview.json')['commands']:error.append('empty_preview')
        status.update(correct=not error,error=error)
        save(record,status);rows.append(status)
        print(path,mode,c['no'],status['correct'],status['outcome'],status.get('code'),round(status['seconds'],2),flush=True)
    assert len(rows)==30
    save(out/'scores.json',rows)
if __name__=='__main__':
    if sys.argv[1]=='freeze':freeze()
    else:
        for p in sys.argv[1]:
            for m in sys.argv[2:] or ['sim_truth','sim_vision','real']:run(p,m)
